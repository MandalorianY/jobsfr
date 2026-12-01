from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache

from babel import Locale

from jobsfr.geography.municipalities import Municipality, MunicipalityIndex, normalize_location_text
from jobsfr.offers.text import clean_text

REGION_CODES = {
    label: code
    for code, labels in {
        "01": ("guadeloupe",),
        "02": ("martinique",),
        "03": ("guyane",),
        "04": ("la reunion",),
        "06": ("mayotte",),
        "11": ("ile de france", "idf"),
        "24": ("centre val de loire", "centre", "cvl"),
        "27": ("bourgogne franche comte", "bourgogne", "franche comte", "bfc"),
        "28": ("normandie", "basse normandie", "haute normandie", "nor"),
        "32": ("hauts de france", "nord pas de calais", "picardie", "hdf"),
        "44": ("grand est", "alsace", "champagne ardenne", "lorraine", "ges"),
        "52": ("pays de la loire", "pdl"),
        "53": ("bretagne", "bre"),
        "75": ("nouvelle aquitaine", "aquitaine", "limousin", "poitou charentes", "naq"),
        "76": ("occitanie", "languedoc roussillon", "midi pyrenees", "occ"),
        "84": ("auvergne rhone alpes", "auvergne", "rhone alpes", "ara"),
        "93": ("provence alpes cote d azur", "pac", "paca"),
        "94": ("corse", "cor"),
    }.items()
    for label in labels
}


def region_code(name: str, index: MunicipalityIndex | None = None) -> str | None:
    return (index.regions.get(name) if index else None) or REGION_CODES.get(name)


_FRANCE = {"fr", "fra", "france"}
_FRENCH_TERRITORIES = {"BL", "CP", "FR", "GF", "GP", "MF", "MQ", "NC", "PF", "PM", "RE", "TF", "WF", "YT"}
_NON_COUNTRY_CODES = {"EU", "EZ", "QO", "UN", "XA", "XB", "ZZ"}
_NON_LOCALITY = _FRANCE | {"remote", "teletravail", "full remote", "hybride", "hybrid"}
STREET_ADDRESS_RE = re.compile(
    r"^\s*\d{1,4}(?:\s*(?:bis|ter))?\s+(?:rue|avenue|boulevard|all[eé]e|chemin|impasse|passage|place|quai|route)\b",
    re.IGNORECASE,
)
_MAILBOX = re.compile(r"^(?:b\.?\s*p\.?|cs)\s*\d+\b", re.IGNORECASE)
_LOCATION_PREFIX = re.compile(r"(?:^|\s)(?P<code>\d{2,5}|2[ab])\s*[-–]\s*(?=\D)", re.IGNORECASE)
_LOCATION_SUFFIX = re.compile(r"\s+-\s+(?:localiser|voir sur la carte)\b.*$", re.IGNORECASE)
_POSTCODE = re.compile(r"\b\d{5}\b")
_EXPLICIT_WORKPLACE = re.compile(
    r"\b(?:lieu (?:du poste|de travail)|localisation|work location)\s*\**\s*:\s*\**\s*"
    r"|\bposte\s+(?:est\s+)?bas[ée]\s+(?:[àa]\s+|dans [^();.!?]{1,60}\(\s*)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Locality:
    municipalities: frozenset[Municipality]
    outside: bool = False


@cache
def _foreign_country_labels() -> frozenset[str]:
    return frozenset(
        normalize_location_text(label)
        for language in ("fr", "en")
        for code, label in Locale.parse(language).territories.items()
        if len(code) == 2 and code not in _FRENCH_TERRITORIES and code not in _NON_COUNTRY_CODES
    ) | {"united states of america"}


def has_foreign_country_label(labels: Iterable[str]) -> bool:
    countries = _foreign_country_labels()
    return any(normalize_location_text(label) in countries for label in labels)


def locality_parts(value: str) -> list[str]:
    value = re.sub(r"\b([fh])/([fh])\b", r"\1-\2", value, flags=re.IGNORECASE)
    if (prefix := _location_prefix(value)) and value[: prefix.start()].rsplit("/", 1)[-1].strip():
        # Some boards prepend the title, including slashes, to the coded locality.
        value = value[prefix.start() :].strip()
    return re.split(r"\s*/\s*", value)


def _location_prefix(value: str) -> re.Match[str] | None:
    for prefix in _LOCATION_PREFIX.finditer(value):
        before = value[: prefix.start()]
        if before.count("(") == before.count(")"):
            return prefix
    return None


def job_posting_location(value: object) -> str | None:
    if isinstance(value, list):
        return " / ".join(part for item in value if (part := job_posting_location(item))) or None
    if not isinstance(value, dict):
        return clean_text(value)
    address = value.get("address")
    if not isinstance(address, dict):
        return clean_text(value.get("name"))
    country = address.get("addressCountry")
    if isinstance(country, dict):
        country = country.get("name") or country.get("identifier")
    parts = (address.get("addressLocality"), address.get("postalCode"), address.get("addressRegion"), country)
    return clean_text(", ".join(str(part) for part in parts if part))


def resolve_locality(
    value: str, index: MunicipalityIndex, aliases: dict[str, tuple[str, ...]], expected_regions: set[str]
) -> Locality:
    value = _LOCATION_SUFFIX.sub("", value)
    prefixes = []
    if prefix := _location_prefix(value):
        prefixes.append(prefix["code"])
        value = value[prefix.end() :]
    parts = [part.strip() for part in re.split(r"[,()]", value) if part.strip()]
    if not parts:
        return Locality(frozenset(), outside=True)
    name, *qualifiers = parts
    if (STREET_ADDRESS_RE.match(name) or _MAILBOX.match(name)) and qualifiers:
        name, *qualifiers = qualifiers
    country = normalize_location_text(qualifiers[-1]) if qualifiers else ""
    if has_foreign_country_label(qualifiers or [name]) or (
        qualifiers
        and re.fullmatch(r"[A-Z]{2}", qualifiers[-1])
        and country not in _FRANCE
        and country not in index.departments
        and not region_code(country, index)
    ):
        return Locality(frozenset(), outside=True)
    postcode = _POSTCODE.search(name)
    if postcode:
        name = (
            name[postcode.end() :]
            if STREET_ADDRESS_RE.match(name)
            else name[: postcode.start()] + name[postcode.end() :]
        )
    else:
        postcode = next((match for part in (*prefixes, *qualifiers) if (match := _POSTCODE.fullmatch(part))), None)
    name = normalize_location_text(name).removeprefix("ville de ")
    if name in _NON_LOCALITY or region_code(name, index) or (not name and not postcode):
        return Locality(frozenset(), outside=True)

    hints = {
        normalize_location_text(part)
        for qualifier in (*prefixes, *qualifiers)
        for part in (qualifier, *re.split(r"\s+[-–]\s+", qualifier))
    }
    departments = {index.departments[hint] for hint in hints if hint in index.departments}
    regions = {code for hint in hints if (code := region_code(hint.removeprefix("fr "), index))}
    if qualifiers and country not in _NON_LOCALITY and not (departments or regions or postcode):
        return Locality(frozenset())
    postal_towns = index.postcodes.get(postcode[0], frozenset()) if postcode else frozenset()
    candidates = index.names.get(name, frozenset()) if name else postal_towns
    if name and not candidates:
        for official, spellings in aliases.items():
            if any(name == normalize_location_text(spelling) for spelling in spellings):
                candidates |= index.names.get(normalize_location_text(official), frozenset())
    qualified = frozenset(
        town
        for town in candidates
        if (not departments or departments == {town.department})
        and (not regions or regions == {town.region})
        and (not postcode or town in postal_towns)
    )
    if qualified:
        return Locality(qualified)
    outside = bool(expected_regions and regions and regions.isdisjoint(expected_regions))
    return Locality(frozenset(), outside=outside)


def explicit_workplace(description: str, index: MunicipalityIndex, aliases: dict[str, tuple[str, ...]]) -> str | None:
    found = {}
    for match in _EXPLICIT_WORKPLACE.finditer(description):
        address = description[match.end() : match.end() + 150]
        address = re.split(r"[.;*!?#\r\n•]|\s+-\s+|\s+près d[e’']", address, maxsplit=1, flags=re.IGNORECASE)[0]
        if postcode := _POSTCODE.search(address):
            city = re.split(r"[,()]", address[postcode.end() :], maxsplit=1)[0].split()
            # A postal address may be followed by prose in HTML flattened by a provider.
            for count in range(len(city), -1, -1):
                candidate = f"{postcode[0]} {' '.join(city[:count])}"
                resolved = resolve_locality(candidate, index, aliases, set()).municipalities
                if len(resolved) == 1 and (count or not city):
                    (town,) = resolved
                    found[town.code] = candidate.strip()
                    break
        else:
            candidate = address.strip(" ,()")
            resolved = resolve_locality(candidate, index, aliases, set()).municipalities
            if len(resolved) == 1:
                (town,) = resolved
                found[town.code] = candidate
    if len(found) == 1:
        return next(iter(found.values()))
    return None
