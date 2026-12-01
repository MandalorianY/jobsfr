from __future__ import annotations

import json

import pytest

from jobsfr.config.settings import LocationScopeConfig
from jobsfr.geography.municipalities import MunicipalityIndex
from jobsfr.geography.scope import (
    location_is_allowed,
    location_is_in_scope,
    location_label,
    location_needs_review,
    offer_location,
)
from jobsfr.source_rules import get_source_rules


@pytest.mark.parametrize(
    "location",
    [
        "Toulouse, Occitanie, France",
        "Blagnac, Occitanie, FR",
        "Ramonville-Saint-Agne, Occitanie, FR",
        "Leguevin, Occitanie, FR",
        "31 - Toulouse",
        "31 - St Orens de Gameville",
        "4 rue du Périgord, Toulouse (Haute-Garonne (31))",
        "CHARGÉ DE RELATIONS PRESSE - UNIVERS MONTAGNE (H/F) 31 - Saint-Orens-de-Gameville",
    ],
)
def test_location_scope_accepts_towns_within_configured_radius(
    location: str, toulouse_scope: LocationScopeConfig
) -> None:
    assert location_is_in_scope(location, toulouse_scope)


@pytest.mark.parametrize(
    "location",
    [
        "Montauban, Occitanie, France",
        "Lille, Nord, Hauts-de-France, France",
        "Paris, Paris, Ile-de-France, France",
        "Occitanie",
        "Toulouze, Occitanie, France",
        "4 rue de Toulouse, Montauban (82)",
        None,
    ],
)
def test_location_scope_rejects_out_of_radius_or_broad_locations(
    location: str | None, toulouse_scope: LocationScopeConfig
) -> None:
    assert not location_is_in_scope(location, toulouse_scope)


def test_location_scope_checks_complete_towns_and_explicit_regions(toulouse_scope: LocationScopeConfig) -> None:
    scope = toulouse_scope.model_copy(
        update={"region_names": ("Occitanie",), "city_coordinates": {"Saint-Jean": (43.661, 1.506)}}
    )
    assert location_is_in_scope("Toulouse, Occitanie, France", scope)
    assert location_is_in_scope("Greater Toulouse Area", scope)
    assert location_is_in_scope("31000 Toulouse", scope)
    assert location_is_in_scope("Paris, Île-de-France, France / Toulouse, Occitanie, France", scope)
    assert not location_is_in_scope("Toulouse, Île-de-France, France", scope)
    assert not location_is_in_scope("Toulouse, Rhône-Alpes, France", scope)
    assert not location_is_in_scope("Saint-Jean-de-Luz", scope)


@pytest.mark.parametrize(
    ("town", "label"),
    [("Toulouse", "Ville de Toulouse"), ("Blagnac", "Blagnacc")],
)
def test_unrecognized_municipal_labels_follow_the_configured_policy(
    town: str, label: str, toulouse_scope: LocationScopeConfig
) -> None:
    review_scope = LocationScopeConfig(centers=toulouse_scope.centers, city_coordinates=toulouse_scope.city_coordinates)
    assert location_is_in_scope(town, review_scope)
    assert location_is_allowed(label, review_scope)
    assert not location_is_in_scope(label, review_scope)
    assert not location_is_allowed(label, toulouse_scope)


def test_emploi_territorial_postal_box_prefix_keeps_the_work_town(toulouse_scope: LocationScopeConfig) -> None:
    normalize = get_source_rules("emploi_territorial").normalize_location
    assert location_is_in_scope(normalize("BP295, Toulouse (Haute-Garonne (31))"), toulouse_scope)
    assert not location_is_in_scope(normalize("B.P. 6, Montauban (82)"), toulouse_scope)


@pytest.fixture
def national_scope(toulouse_scope: LocationScopeConfig) -> LocationScopeConfig:
    regions = {"11": "Île-de-France", "24": "Centre-Val de Loire", "27": "Bourgogne-Franche-Comté", "76": "Occitanie"}
    departments = {"21": "Côte-d'Or", "31": "Haute-Garonne", "45": "Loiret", "75": "Paris", "81": "Tarn"}

    def commune(
        name: str, code: str, department: str, region: str, postcode: str, point: tuple[float, float], **extra: object
    ) -> dict[str, object]:
        return {
            "nom": name,
            "code": code,
            "codeDepartement": department,
            "codeRegion": region,
            "region": {"code": region, "nom": regions[region]},
            "departement": {"code": department, "nom": departments[department]},
            "codesPostaux": [postcode],
            "centre": {"coordinates": point},
            **extra,
        }

    index = MunicipalityIndex.from_geo_api(
        json.dumps(
            [
                commune("Toulouse", "31555", "31", "76", "31000", (1.4328, 43.6007)),
                commune("Saint-Sauveur", "31516", "31", "76", "31790", (1.3947, 43.749)),
                commune("Saint-Sauveur", "21571", "21", "27", "21270", (5.4084, 47.3579)),
                commune("Saint-Orens-de-Gameville", "31506", "31", "76", "31650", (1.5332, 43.555)),
                commune(
                    "Puygouzon",
                    "81218",
                    "81",
                    "76",
                    "81990",
                    (2.1836, 43.8809),
                    deleguees=[{"nom": "Labastide-Dénat", "code": "81113"}],
                ),
                commune("Orléans", "45234", "45", "24", "45000", (1.9122, 47.8734)),
                commune("Paris", "75056", "75", "11", "75007", (2.35, 48.86)),
                commune("Paris 7e Arrondissement", "75107", "75", "11", "75007", (2.3115, 48.8548), codeParent="75056"),
            ]
        )
    )
    return toulouse_scope.model_copy(
        update={"region_names": ("Occitanie",), "include_unrecognized": True, "municipality_index": index}
    )


@pytest.mark.parametrize(
    ("raw", "label"),
    [
        ("TOULOUSE, OCC, FR", "Toulouse"),
        ("Chargé(e) de communication (H/F) 31 - TOULOUSE", "Toulouse"),
        ("Assistant / Assistante de communication (H/F) 31 - TOULOUSE", "Toulouse"),
        ("BP295, Toulouse (Haute-Garonne (31))", "Toulouse"),
        ("Ville de Toulouse", "Toulouse"),
        ("Saint-Sauveur (31790)", "Saint-Sauveur (31)"),
    ],
)
def test_official_town_names_and_qualifiers(raw: str, label: str, national_scope: LocationScopeConfig) -> None:
    assert location_is_in_scope(raw, national_scope)
    assert location_label(raw, national_scope) == label
    assert location_is_in_scope(label, national_scope)


def test_national_lookup_distinguishes_outside_and_ambiguous(national_scope: LocationScopeConfig) -> None:
    for label, town in (
        ("Orléans, Centre, France", "Orléans"),
        ("Orléans, CVL, FR", "Orléans"),
        ("Paris 07", "Paris"),
        ("Paris 7ème", "Paris"),
        ("Labastide-Dénat, OCC, FR", "Puygouzon"),
        ("Saint-Sauveur (21)", "Saint-Sauveur (21)"),
    ):
        assert location_label(label, national_scope) == town
        assert not location_is_allowed(label, national_scope)
    for location in ("Saint-Sauveur, FR", "Haute-Garonne, France", "Greater Toulouse Area", "Toulouse, 81, France"):
        assert location_needs_review(location, national_scope)
        assert not location_label(location, national_scope)

    index = national_scope.municipality_index
    assert index is not None
    assert index.regions["cvl"] == "24"


@pytest.mark.parametrize("with_index", [False, True])
@pytest.mark.parametrize("label", ["Bruxelles, Belgique", "Marrakech, Maroc", "Casablanca, Morocco", "Maroc"])
def test_explicit_foreign_country_is_excluded(
    label: str, with_index: bool, national_scope: LocationScopeConfig
) -> None:
    scope = national_scope if with_index else national_scope.model_copy(update={"municipality_index": None})
    assert not location_is_allowed(label, scope)
    assert not location_needs_review(label, scope)


def test_uses_explicit_workplace_when_the_reported_town_is_unresolved(national_scope: LocationScopeConfig) -> None:
    for location, description, expected in (
        ("Saint-Sauveur, France", "Poste basé à Saint-Sauveur (31) ? Déplacements ponctuels", "Saint-Sauveur (31)"),
        (
            "Toulouse Métropole, France",
            "Localisation : Laboratoire 11 31650 Saint-Orens-de-Gameville ### Présentation",
            "Saint-Orens-de-Gameville",
        ),
        ("Orléans, Centre, France", "Localisation : Toulouse", "Orléans"),
    ):
        address = offer_location(location, description, national_scope)
        assert location_label(address, national_scope) == expected

    assert (
        offer_location("Greater Toulouse Area", "L'équipe se déplace à Toulouse.", national_scope)
        == "Greater Toulouse Area"
    )

    raw = {"json_ld": {"jobLocation": {"address": {"addressLocality": "Saint-Sauveur", "postalCode": "31790"}}}}
    address = offer_location("Saint-Sauveur", None, national_scope, raw=raw)
    assert location_label(address, national_scope) == "Saint-Sauveur (31)"
