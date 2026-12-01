"""Recognize location qualifiers on an otherwise known employer name."""

import re
from functools import cache

from babel import Locale
from babel.core import get_global

from jobsfr.geography.localities import region_code
from jobsfr.geography.municipalities import MunicipalityIndex, normalize_location_text

_SITE_PREFIX = re.compile(r"^(?:(?:campus|site|antenne|agence|bureau|branch|office|region)\b\s*)")
_PLACE_PREFIX = re.compile(r"^(?:(?:d|de|du|des|a|by|grand|grande|region)\s+)+")
_PLACE_NUMBER = re.compile(r"(?<=\D)\s*\d{1,5}$")
_DIRECTION = re.compile(r"(?:nord|sud)(?: (?:est|ouest))?|est|ouest")
_AREAS = frozenset(
    {"fr", "fra", "eu", "ue", "outre mer", "antilles", "caraibes", "aura", "provence", "grande bretagne"}
)


@cache
def _international_places() -> frozenset[str]:
    locales = (Locale.parse("fr"), Locale.parse("en"))
    countries = {
        label
        for locale in locales
        for code, label in locale.territories.items()
        if code.isalpha() or (code.isdecimal() and code != "001")
    }
    zones = get_global("zone_territories")
    cities = {
        label
        for zone, territory in zones.items()
        if territory != "ZZ" and "/" in zone
        for label in (zone.rsplit("/", 1)[-1], *(locale.time_zones.get(zone, {}).get("city") for locale in locales))
        if label
    }
    return frozenset(normalize_location_text(label.replace("_", " ")) for label in countries | cities)


def is_employer_location(
    value: str, municipalities: MunicipalityIndex | None = None, *, allow_named_campus: bool = False
) -> bool:
    words = normalize_location_text(value).split()
    if not words or len(words) > 16:
        return False
    places = _international_places()
    reachable = {0}
    for start in range(len(words)):
        if start not in reachable:
            continue
        for end in range(start + 1, len(words) + 1):
            part = " ".join(words[start:end])
            if _is_place(part, places, municipalities):
                reachable.add(end)
    if len(words) in reachable:
        return True
    # A school can name a campus after a district or business park outside the municipality directory.
    return allow_named_campus and words[0] == "campus" and 2 <= len(words) <= 9


def _is_place(value: str, countries: frozenset[str], municipalities: MunicipalityIndex | None) -> bool:
    place = _PLACE_NUMBER.sub("", _PLACE_PREFIX.sub("", _SITE_PREFIX.sub("", value))).strip()
    return bool(
        place in countries
        or place in _AREAS
        or _DIRECTION.fullmatch(place)
        or region_code(place, municipalities)
        or municipalities
        and (
            place in municipalities.names or place in municipalities.departments or place in municipalities.short_names
        )
    )
