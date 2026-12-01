from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable
from functools import lru_cache
from typing import Literal, Protocol

from jobsfr.geography.localities import (
    STREET_ADDRESS_RE,
    explicit_workplace,
    has_foreign_country_label,
    job_posting_location,
    locality_parts,
    region_code,
    resolve_locality,
)
from jobsfr.geography.municipalities import MunicipalityIndex, normalize_location_text, region_labels
from jobsfr.offers.text import clean_text


class LocationCenter(Protocol):
    name: str
    latitude: float
    longitude: float


class LocationScope(Protocol):
    enabled: bool
    include_unrecognized: bool
    radius_km: float
    city_coordinates: dict[str, tuple[float, float]]
    region_names: tuple[str, ...]
    known_city_names: frozenset[str]
    city_aliases: dict[str, tuple[str, ...]]
    municipality_index: MunicipalityIndex | None

    @property
    def centers(self) -> tuple[LocationCenter, ...]: ...


def location_is_in_scope(location: object | None, scope: LocationScope) -> bool:
    return _location_match(location, scope) == "inside"


def location_is_allowed(location: object | None, scope: LocationScope) -> bool:
    match = _location_match(location, scope)
    return match == "inside" or (scope.include_unrecognized and match == "unrecognized")


def location_needs_review(location: object | None, scope: LocationScope) -> bool:
    return scope.include_unrecognized and _location_match(location, scope) == "unrecognized"


def location_label(location: object | None, scope: LocationScope) -> str:
    return _resolve_municipalities(location, scope)[1] if scope.municipality_index else ""


def offer_location(
    location: str | None, description: object | None, scope: LocationScope, *, raw: object = None
) -> str | None:
    index = scope.municipality_index
    if index is None:
        return location
    if location:
        result, label = _resolve_municipalities(location, scope)
        if label or result == "outside":
            return location
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    if (
        isinstance(raw, dict)
        and isinstance(job := raw.get("json_ld"), dict)
        and (address := job_posting_location(job.get("jobLocation")))
        and location_label(address, scope)
    ):
        return address
    if isinstance(description, str):
        return explicit_workplace(description, index, scope.city_aliases) or location
    return location


def _resolve_municipalities(
    location: object | None, scope: LocationScope
) -> tuple[Literal["inside", "outside", "unrecognized"], str]:
    index = scope.municipality_index
    assert index is not None
    if not (address := clean_text(location)):
        return "outside", ""
    expected = {code for name in scope.region_names if (code := region_code(normalize_location_text(name), index))}
    inside = False
    unresolved = False
    labels = []
    for part in locality_parts(address):
        result = resolve_locality(part, index, scope.city_aliases, expected)
        if result.outside:
            continue
        if len(result.municipalities) != 1:
            unresolved = True
            continue
        (town,) = result.municipalities
        inside |= coordinates_are_in_scope(town.coordinates, scope)
        homonyms = index.names[normalize_location_text(town.name)]
        if len(homonyms) <= 1:
            labels.append(town.name)
        elif sum(item.department == town.department for item in homonyms) == 1:
            labels.append(f"{town.name} ({town.department.upper()})")
        else:
            labels.append(part)
    match = "inside" if inside else "unrecognized" if unresolved else "outside"
    label = " / ".join(dict.fromkeys(labels))
    return match, (address if unresolved and label else label)


def _location_match(location: object | None, scope: LocationScope) -> Literal["inside", "outside", "unrecognized"]:
    if not scope.enabled:
        return "inside"
    if not location:
        return "outside"
    if scope.municipality_index is not None:
        return _resolve_municipalities(location, scope)[0]
    address = re.sub(r"^.*\)\s+(?=\d{2,5}\s*[-–])", "", str(location))
    pattern, known_coordinates = _patterns_for_scope(scope)
    if pattern is None:
        return "outside"
    local_regions = {
        label: region_code(normalize_location_text(name)) or normalize_location_text(name)
        for name in scope.region_names
        for label in region_labels(name)
    }
    expected = set(local_regions.values())
    unrecognized = False
    for place in address.split("/"):
        locality, *qualifiers = re.split(r"[,()]", place)
        if qualifiers and STREET_ADDRESS_RE.match(locality):
            locality, *qualifiers = qualifiers
        if has_foreign_country_label(qualifiers or [locality]):
            continue
        regions = {
            code
            for part in qualifiers
            if (code := local_regions.get(name := normalize_location_text(part)) or region_code(name))
        }
        if expected and regions - expected:
            continue
        locality = re.split(r"\b\d{2,5}\s*[-–]\s*", locality)[-1]
        name = normalize_location_text(locality)
        name = re.sub(
            r"^(?:greater |\d{2,5} )"
            r"| (?:area|et peripherie|\d{2,5}|\d{1,2}(?:er|e|eme)?(?: arrondissement)?)$",
            "",
            name,
        )
        if pattern.fullmatch(name):
            return "inside"
        if (
            name
            and not name.isdecimal()
            and name not in {"fr", "france", "remote", "teletravail"}
            and name not in local_regions
            and not region_code(name)
            and name not in known_coordinates
            and name not in scope.known_city_names
        ):
            unrecognized = True
    return "unrecognized" if unrecognized else "outside"


def mentions_location_in_scope(text: object | None, scope: LocationScope) -> bool:
    if not scope.enabled:
        return True
    pattern, _ = _patterns_for_scope(scope)
    return pattern is not None and pattern.search(normalize_location_text(text)) is not None


def _patterns_for_scope(scope: LocationScope) -> tuple[re.Pattern[str] | None, frozenset[str]]:
    return _scope_patterns(
        scope.radius_km,
        tuple((center.name, center.latitude, center.longitude) for center in scope.centers),
        tuple(scope.city_coordinates.items()),
    )


def coordinates_are_in_scope(location: tuple[float, float], scope: LocationScope) -> bool:
    return _within_radius(location, scope.radius_km, ((center.latitude, center.longitude) for center in scope.centers))


def _within_radius(location: tuple[float, float], radius_km: float, centers: Iterable[tuple[float, float]]) -> bool:
    return any(_distance_km(location, center) <= radius_km for center in centers)


@lru_cache(maxsize=32)
def _scope_patterns(
    radius_km: float,
    centers: tuple[tuple[str, float, float], ...],
    cities: tuple[tuple[str, tuple[float, float]], ...],
) -> tuple[re.Pattern[str] | None, frozenset[str]]:
    coordinates = {normalized: point for city, point in cities if (normalized := normalize_location_text(city))}
    coordinates.update({normalize_location_text(city): (latitude, longitude) for city, latitude, longitude in centers})
    center_points = tuple((latitude, longitude) for _, latitude, longitude in centers)
    nearby = {city for city, point in coordinates.items() if city and _within_radius(point, radius_km, center_points)}
    pattern = re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(nearby))) + r")\b") if nearby else None
    return pattern, frozenset(coordinates)


def _distance_km(left: tuple[float, float], right: tuple[float, float]) -> float:
    radius_km = 6371.0088
    left_lat, left_lon = math.radians(left[0]), math.radians(left[1])
    right_lat, right_lon = math.radians(right[0]), math.radians(right[1])
    delta_lat = right_lat - left_lat
    delta_lon = right_lon - left_lon
    haversine = math.sin(delta_lat / 2) ** 2 + math.cos(left_lat) * math.cos(right_lat) * math.sin(delta_lon / 2) ** 2
    return 2 * radius_km * math.asin(math.sqrt(haversine))
