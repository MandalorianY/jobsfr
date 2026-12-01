from pathlib import Path
from typing import Never

import httpx
import pytest
from typer.testing import CliRunner

from jobsfr import cli
from jobsfr.catalogs import updates as catalog_updates
from jobsfr.catalogs.company_types import (
    COMPANY_TYPES_PATH,
    bundled_company_catalog,
    has_company_type,
    parse_company_catalog,
)
from jobsfr.cli import runner as cli_run
from jobsfr.config import SearchConfig
from jobsfr.geography.municipalities import Municipality, MunicipalityIndex
from jobsfr.storage import JobStore

CSV = "company,type,sources\nExample Portage,portage_salarial,https://example.test\n"


@pytest.fixture
def employer_municipalities() -> MunicipalityIndex:
    town = Municipality("42218", "Saint-Étienne", "42", "84", (45.44, 4.38))
    suburb = Municipality("93051", "Noisy-le-Grand", "93", "11", (48.85, 2.55))
    return MunicipalityIndex(
        names={"saint etienne": frozenset({town}), "noisy le grand": frozenset({suburb})},
        postcodes={},
        departments={"loire": "42"},
        regions={},
    )


def test_company_types_match_locations_from_shared_geography(employer_municipalities: MunicipalityIndex) -> None:
    catalog = parse_company_catalog(
        CSV
        + "Example School,private_school,https://example.test\n"
        + "Example Agency,recruitment_agency,https://example.test\n"
        + "Example Agency France,temporary_staffing,https://example.test\n"
    )
    for label, kind in (
        ("Example Portage – St-Étienne 2 (France) SAS", "portage_salarial"),
        ("Example Portage Cameroun", "portage_salarial"),
        ("Example Agency (Noisy)", "recruitment_agency"),
        ("Example Agency France", "temporary_staffing"),
        ("Example School - Campus de Sophia Antipolis", "private_school"),
    ):
        assert has_company_type(label, (kind,), catalog, employer_municipalities)
    assert not has_company_type("Example Agency France", ("recruitment_agency",), catalog, employer_municipalities)
    assert not has_company_type("Example Agency Office Solutions", ("recruitment_agency",), catalog)


def test_corroborated_esn_brand_matches_location_suffixes_and_short_typos() -> None:
    catalog = parse_company_catalog(
        "company,type,sources\nAlten,esn,https://www.alten.com/country/france/\n"
        "AKTEA,sirene_it_services,https://annuaire-entreprises.data.gouv.fr/entreprise/485221212\n"
        "Smile,esn,https://example.test/catalog\n"
        "Example Consulting,esn,https://annuaire-entreprises.data.gouv.fr/entreprise/123456789\n"
        "Example Consulting Lyon,esn,https://annuaire-entreprises.data.gouv.fr/entreprise/123456789\n"
    )
    for brand in ("alten toulouse", "alten lille", "alten france", "alten canada", "akten", "akten lille"):
        assert catalog.match_types(brand) == {"esn"}
    assert catalog.match_types("example consulting belgium") == {"esn"}
    assert catalog.match_types("aktea") == {"sirene_it_services"}
    for unrelated in ("altenberg hospital", "hospital alten", "smile dental"):
        assert not catalog.match_types(unrelated)
    assert has_company_type("WOLSOME", ("esn",))


def test_catalog_filters_consulting_and_it_services_independently() -> None:
    def exclude(*types: str) -> SearchConfig:
        return SearchConfig(
            company_catalog_path=COMPANY_TYPES_PATH,
            filters={"company": {"exclude": {"types": types}}},
        )

    consulting = exclude("consulting_advisory").filters.company
    it_services = exclude("esn", "sirene_it_services").filters.company
    for label in (
        "Accenture France",
        "Deloitte & Associés",
        "KPMG Advisory SAS",
        "PwC Advisory",
        "EY-Parthenon",
        "Sia Lyon",
        "Wavestone",
        "Capgemini Invent Toulouse",
        "Sopra Steria Next France",
        "Talan Consulting Toulouse",
    ):
        assert not consulting.allows(label), label
        assert it_services.allows(label), label

    for label in (
        "Accenture Technology Solutions Lyon",
        "BDO Software and Services Lyon",
        "Capgemini Toulouse",
        "Sopra Steria",
        "Talan",
        "Wolsome",
    ):
        assert consulting.allows(label), label
        assert not it_services.allows(label), label


def test_catalog_refresh_reuses_last_valid_snapshot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    now = 100_000.0
    requested_etags: list[str | None] = []
    responses = iter(
        (
            (200, CSV, '"abc"'),
            (304, "", '"abc"'),
            (200, CSV.replace("Example Portage", "New Portage"), '"def"'),
            (200, "bad CSV", '"bad"'),
        )
    )

    def get(url: str, *, headers: dict[str, str], timeout: float) -> httpx.Response:
        assert url == catalog_updates.CATALOG_URL
        requested_etags.append(headers.get("If-None-Match"))
        status, content, etag = next(responses)
        return httpx.Response(status, text=content, headers={"ETag": etag}, request=httpx.Request("GET", url))

    monkeypatch.setattr(catalog_updates, "time", lambda: now)
    monkeypatch.setattr(catalog_updates.httpx, "get", get)
    database = tmp_path / "jobs.duckdb"
    catalog = catalog_updates.resolve_company_catalog(database, None, refresh=True)
    assert catalog.types == {"portage_salarial": frozenset({"example portage"})}
    assert catalog_updates.resolve_company_catalog(database, None, refresh=True) == catalog
    assert catalog_updates.resolve_company_catalog(database, None, refresh=False) == catalog
    now += 86_400
    assert catalog_updates.resolve_company_catalog(database, None, refresh=True) == catalog
    now += 86_400
    updated = catalog_updates.resolve_company_catalog(database, None, refresh=True)
    assert updated.types == {"portage_salarial": frozenset({"new portage"})}
    assert updated.revision != catalog.revision
    now += 86_400
    assert catalog_updates.resolve_company_catalog(database, None, refresh=True) == updated
    assert catalog_updates.resolve_company_catalog(database, None, refresh=False) == updated
    assert requested_etags == [None, '"abc"', '"abc"', '"def"']


@pytest.mark.parametrize(
    ("aliases", "error"),
    [
        ("Élan Conseil | ...", "empty or unusable alias"),
        ("Élan Conseil | Example Portage SAS", "Duplicate employer name or alias"),
        ("Élan Conseil | Elan Conseil SARL", "Duplicate employer name or alias"),
    ],
)
def test_catalog_rejects_unusable_and_duplicate_aliases(aliases: str, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        parse_company_catalog(
            f"company,type,sources,aliases\nExample Portage,portage_salarial,https://example.test,{aliases}\n"
        )


def test_unavailable_catalog_uses_bundled_snapshot_and_backs_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    requests = 0

    def get(url: str, *, headers: dict[str, str], timeout: float) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(503, request=httpx.Request("GET", url))

    monkeypatch.setattr(catalog_updates.httpx, "get", get)
    database = tmp_path / "jobs.duckdb"
    assert catalog_updates.resolve_company_catalog(database, None, refresh=False) == bundled_company_catalog()
    assert requests == 0
    for _ in range(2):
        assert catalog_updates.resolve_company_catalog(database, None, refresh=True) == bundled_company_catalog()
    assert requests == 1


def test_pinned_catalog_stays_local(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def forbidden(*args: object, **kwargs: object) -> Never:
        raise AssertionError("Pinned catalogs must be loaded locally")

    monkeypatch.setattr(catalog_updates.httpx, "get", forbidden)
    pinned = tmp_path / "catalog.csv"
    pinned.write_text(
        "company,type,sources,aliases\n"
        "Example Portage,portage_salarial,https://example.test,Élan Conseil | Portage Express\n"
        "Other Portage,portage_salarial,https://example.test,\n",
        encoding="utf-8",
    )
    config = SearchConfig(
        _refresh_company_catalog=True,
        company_catalog_path=pinned,
        filters={"company": {"exclude": {"types": ["portage_salarial"]}}},
    )
    assert not config.filters.company.allows("Example Portage SAS")
    assert not config.filters.company.allows("Elan Conseil SARL")
    assert not config.filters.company.allows("Portage Express")
    assert not config.filters.company.allows("Other Portage")
    assert not config.filters.company.allows("Elan Conseil France")
    assert config.filters.company.allows("Elan Conseil Studio")
    assert config.company_catalog_revision


def test_online_cli_refreshes_before_validating_types(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, employer_municipalities: MunicipalityIndex
) -> None:
    def get(url: str, *, headers: dict[str, str], timeout: float) -> httpx.Response:
        return httpx.Response(200, text=CSV, request=httpx.Request("GET", url))

    def scrape(config: SearchConfig, store: JobStore, *, progress: cli_run.ProgressReporter) -> dict[str, int]:
        offer = {"title": "Example coordinator", "company": "Example Portage St-Étienne", "source": "indeed"}
        assert not config.filters.allows(offer.get)
        offer["source"] = "linkedin"
        assert config.filters.allows(offer.get)
        assert config.company_catalog_revision
        return {}

    monkeypatch.setattr(catalog_updates.httpx, "get", get)

    def route(config: SearchConfig, *, write_cache: bool) -> SearchConfig:
        scope = config.location_scope.model_copy(update={"municipality_index": employer_municipalities})
        return config.model_copy(update={"location_scope": scope})

    monkeypatch.setattr(cli_run, "route_location_overrides", route)
    monkeypatch.setattr(cli_run, "scrape_jobspy_sources", scrape)
    profile = tmp_path / "profile.yaml"
    profile.write_text(
        'queries: [example coordinator]\nlocations: ["Toulouse, France"]\n'
        "location_scope: {enabled: false}\n"
        "filters: {by_source: {indeed: {company: {exclude: {types: [portage_salarial]}}}}}\n",
        encoding="utf-8",
    )
    status_args = [
        "--profile",
        str(profile),
        "--db",
        str(tmp_path / "jobs.duckdb"),
    ]
    args = [
        *status_args,
        "--export-dir",
        str(tmp_path / "exports"),
        "--log-file",
        str(tmp_path / "jobs.jsonl"),
    ]
    result = CliRunner().invoke(cli.app, ["search", *args, "--skip-custom"])
    assert result.exit_code == 0, result.output

    def forbidden(*args: object, **kwargs: object) -> Never:
        raise AssertionError("Offline commands must not fetch a catalog")

    monkeypatch.setattr(catalog_updates.httpx, "get", forbidden)
    for command in (["export", *args], ["status", "--json", *status_args], ["status", *status_args]):
        result = CliRunner().invoke(cli.app, command)
        assert result.exit_code == 0, result.output
