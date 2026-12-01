"""Load the employer catalog and look up employer types."""

import csv
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import cached_property, lru_cache
from hashlib import sha256
from io import StringIO
from pathlib import Path
from urllib.parse import urlsplit

import pandas as pd
from pandera.errors import SchemaError, SchemaErrors
from rapidfuzz import process
from rapidfuzz.distance import Levenshtein

from jobsfr.catalogs.employer_locations import is_employer_location
from jobsfr.catalogs.schema import CompanyCatalogSchema
from jobsfr.geography.municipalities import MunicipalityIndex
from jobsfr.offers.text import company_name_key, normalize_match_text

CATALOG_SOURCE_PATH = Path("datasets/employers/v1/company_types.csv")
_CATALOG_DIR = Path(__file__).resolve().parent
_SIRENE_COMPANY_URL = "https://annuaire-entreprises.data.gouv.fr/entreprise/"
_CONSULTING_TYPE = "consulting_advisory"
_SITE_ARTICLE = re.compile(r"\b(site|campus) (?:de |d )")
COMPANY_TYPES_PATH = (
    _CATALOG_DIR.parents[2] / CATALOG_SOURCE_PATH
    if _CATALOG_DIR.parents[1].name == "src"
    else _CATALOG_DIR / CATALOG_SOURCE_PATH.name
)


@dataclass(frozen=True)
class CompanyCatalog:
    types: dict[str, frozenset[str]]
    revision: str
    esn_brands: frozenset[str] = frozenset()
    consulting_brands: frozenset[str] = frozenset()

    @cached_property
    def types_by_name(self) -> dict[str, set[str]]:
        names: dict[str, set[str]] = defaultdict(set)
        for kind, companies in self.types.items():
            for company in companies:
                names[company].add(kind)
        return names

    @cached_property
    def short_typo_candidates(self) -> dict[tuple[str, str], list[str]]:
        candidates: dict[tuple[str, str], list[str]] = defaultdict(list)
        for name in self.types_by_name:
            if len(name) >= 5 and " " not in name:
                candidates[name[0], name[-1]].append(name)
        return candidates

    def _matches_esn_typo(self, first: str) -> bool:
        if len(first) < 5 or first in self.types_by_name:
            return False
        candidates = self.short_typo_candidates.get((first[0], first[-1]), ())
        matches = process.extract(first, candidates, scorer=Levenshtein.distance, score_cutoff=1, limit=2)
        return len(matches) == 1 and matches[0][0] in self.esn_brands

    def match_types(self, name: str, municipalities: MunicipalityIndex | None = None) -> set[str]:
        exact = self.types_by_name.get(name)
        if exact is not None:
            return exact
        site_name = _SITE_ARTICLE.sub(r"\1 ", name)
        if site_name != name and (site_types := self.types_by_name.get(site_name)):
            return site_types
        parts = name.split(" ")
        specific_types: set[str] | None = None
        for end in range(len(parts) - 1, 0, -1):
            prefix = " ".join(parts[:end])
            types = self.types_by_name.get(prefix)
            specific_types = specific_types or types
            if types and is_employer_location(
                " ".join(parts[end:]), municipalities, allow_named_campus="private_school" in types
            ):
                return types
            if prefix in self.consulting_brands:
                # A named subsidiary can have a different type from its parent.
                return specific_types or {_CONSULTING_TYPE}
            if prefix in self.esn_brands:
                return {"esn"}
        if self.esn_brands and self._matches_esn_typo(parts[0]):
            return {"esn"}
        return set()


def parse_company_catalog(content: str, *, name: str = "company_types.csv") -> CompanyCatalog:
    names: dict[str, set[str]] = defaultdict(set)
    esn_brands: set[str] = set()
    consulting_brands: set[str] = set()
    esns_by_siren: dict[str, set[str]] = defaultdict(set)
    try:
        with StringIO(content.removeprefix("\ufeff"), newline="") as stream:
            rows = csv.reader(stream, strict=True)
            columns = pd.Index(next(rows, []))
            records = [row for row in rows if row]
        catalog = CompanyCatalogSchema.validate(pd.DataFrame(records, columns=columns, dtype="str"))
        catalog = catalog.assign(aliases=catalog.get("aliases", ""))
        for company, kind, sources, aliases in catalog[["company", "type", "sources", "aliases"]].itertuples(
            index=False, name=None
        ):
            alternate_names = aliases.split("|") if isinstance(aliases, str) and aliases.strip() else []
            for label in (company, *alternate_names):
                brand = company_name_key(label)
                if not brand:
                    raise ValueError(f"{company!r} has an empty or unusable alias")
                if brand in names[kind]:
                    raise ValueError(f"Duplicate employer name or alias {label.strip()!r} for {kind!r}")
                names[kind].add(brand)
                if kind == _CONSULTING_TYPE:
                    if " " in brand or any(
                        _website_name(url).partition(" ")[0] == brand for url in sources.split(" | ")
                    ):
                        consulting_brands.add(brand)
                    continue
                if kind != "esn" or len(brand) < 5:
                    continue
                for url in sources.split(" | "):
                    if url.startswith(_SIRENE_COMPANY_URL):
                        esns_by_siren[url].add(brand)
                        continue
                    if _website_name(url) in {brand, brand.removesuffix(" technologie").removesuffix(" technology")}:
                        esn_brands.add(brand)
    except (csv.Error, SchemaError, SchemaErrors, ValueError) as exc:
        raise ValueError(f"{name}: {exc}") from exc

    for registered_names in esns_by_siren.values():
        esn_brands.update(
            brand for brand in registered_names if any(name.startswith(brand + " ") for name in registered_names)
        )
    return CompanyCatalog(
        types={kind: frozenset(companies) for kind, companies in names.items()},
        revision=sha256(content.encode("utf-8")).hexdigest(),
        esn_brands=frozenset(esn_brands),
        consulting_brands=frozenset(consulting_brands),
    )


def _website_name(url: str) -> str:
    host = urlsplit(url).hostname or ""
    domain, _, _ = host.rpartition(".")
    return normalize_match_text(domain.rsplit(".", 1)[-1])


def read_company_catalog(path: Path) -> CompanyCatalog:
    return parse_company_catalog(path.read_bytes().decode("utf-8"), name=path.name)


@lru_cache(maxsize=1)
def bundled_company_catalog() -> CompanyCatalog:
    return read_company_catalog(COMPANY_TYPES_PATH)


def company_types() -> dict[str, frozenset[str]]:
    return bundled_company_catalog().types


def has_company_type(
    value: object,
    types: tuple[str, ...],
    catalog: CompanyCatalog | None = None,
    municipalities: MunicipalityIndex | None = None,
) -> bool:
    if not isinstance(value, str) or not types:
        return False
    key = company_name_key(value)
    matched = (catalog or bundled_company_catalog()).match_types(key, municipalities)
    return not matched.isdisjoint(types)
