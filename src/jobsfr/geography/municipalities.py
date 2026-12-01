from __future__ import annotations

import re
import time
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from functools import cached_property, lru_cache
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory

import httpx
import structlog
from pydantic import BaseModel, TypeAdapter

from jobsfr.runtime.files import write_text_atomically

log = structlog.get_logger(__name__)


def normalize_location_text(value: object | None) -> str:
    if value is None:
        return ""
    text = unicodedata.normalize("NFKD", str(value))
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub(r"[^a-zA-Z0-9]+", " ", text).casefold()
    text = re.sub(r"\bste\s+", "sainte ", text)
    text = re.sub(r"\bst\s+", "saint ", text)
    return re.sub(r"\s+", " ", text).strip()


class _PlaceName(BaseModel):
    code: str
    nom: str


class _Point(BaseModel):
    coordinates: tuple[float, float]


class _GeoCommune(_PlaceName):
    codeDepartement: str
    codeRegion: str
    codesPostaux: tuple[str, ...] | None = None
    departement: _PlaceName
    centre: _Point
    region: _PlaceName | None = None
    codeParent: str | None = None
    deleguees: tuple[_PlaceName, ...] | None = None
    associees: tuple[_PlaceName, ...] | None = None


_COMMUNES = TypeAdapter(list[_GeoCommune])
_FIELDS = "nom,code,codeParent,codeDepartement,departement,codeRegion,region,codesPostaux,centre,deleguees,associees"
_ARRONDISSEMENT = re.compile(r"(.+) (\d+)(?:er|e) arrondissement$")
_CACHE_NAME = "municipalities-v1.json"
_REFRESH_SECONDS = 30 * 24 * 60 * 60


def region_labels(name: str) -> set[str]:
    label = normalize_location_text(name)
    words = label.split()
    initials = "".join(word[0] for word in words if word not in {"d", "de", "des", "du", "et", "la", "le", "les"})
    return {label, initials} if len(initials) >= 3 else {label}


@dataclass(frozen=True, slots=True)
class Municipality:
    code: str
    name: str
    department: str
    region: str
    coordinates: tuple[float, float]


@dataclass(frozen=True)
class MunicipalityIndex:
    names: dict[str, frozenset[Municipality]]
    postcodes: dict[str, frozenset[Municipality]]
    departments: dict[str, str]
    regions: dict[str, str]

    @cached_property
    def short_names(self) -> frozenset[str]:
        return frozenset(
            head for name in self.names if (parts := name.split()) and len(parts) > 1 and len(head := parts[0]) >= 5
        )

    @classmethod
    def from_geo_api(cls, data: str) -> MunicipalityIndex:
        communes = _COMMUNES.validate_json(data)
        if not communes:
            raise ValueError("The Geo API returned no municipalities")
        municipalities = {
            town.code: Municipality(
                town.code,
                town.nom,
                town.codeDepartement.casefold(),
                town.codeRegion,
                (town.centre.coordinates[1], town.centre.coordinates[0]),
            )
            for town in communes
            if town.codeParent is None
        }
        names: defaultdict[str, set[Municipality]] = defaultdict(set)
        without_articles: defaultdict[str, set[Municipality]] = defaultdict(set)
        postcodes: defaultdict[str, set[Municipality]] = defaultdict(set)
        departments = {}
        for town in communes:
            if (municipality := municipalities.get(town.codeParent or town.code)) is None:
                continue
            department = town.codeDepartement.casefold()
            departments[department] = department
            departments[normalize_location_text(town.departement.nom)] = department
            for postcode in town.codesPostaux or ():
                postcodes[postcode].add(municipality)
            for place in (town, *(town.deleguees or ()), *(town.associees or ())):
                name = normalize_location_text(place.nom)
                names[name].add(municipality)
                short = re.sub(r"^(?:la |le |les |l )", "", name)
                if short != name:
                    without_articles[short].add(municipality)
                if town.codeParent and (arrondissement := _ARRONDISSEMENT.fullmatch(name)):
                    city, number = arrondissement.groups()
                    for alias in (
                        f"{city} {number}",
                        f"{city} {int(number):02}",
                        f"{city} {number}eme",
                        name.removesuffix(" arrondissement"),
                    ):
                        names[alias].add(municipality)
        for name, towns in without_articles.items():
            names.setdefault(name, towns)
        regions = {town.region.code: town.region.nom for town in communes if town.region}
        return cls(
            {name: frozenset(towns) for name, towns in names.items()},
            {code: frozenset(towns) for code, towns in postcodes.items()},
            departments,
            {label: code for code, name in regions.items() for label in region_labels(name)},
        )


@lru_cache(maxsize=4)
def _read_municipality_index(path: Path, modified_at: int) -> MunicipalityIndex:
    return MunicipalityIndex.from_geo_api(path.read_text(encoding="utf-8"))


def load_municipality_index(
    cache_dir: Path, client: httpx.Client | None = None, *, write_cache: bool = True
) -> MunicipalityIndex | None:
    path = cache_dir / _CACHE_NAME
    cached = None
    try:
        modified = path.stat()
        cached = _read_municipality_index(path, modified.st_mtime_ns)
        if cached.regions and time.time() - modified.st_mtime < _REFRESH_SECONDS:
            return cached
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        log.warning("municipality_cache_unreadable", path=str(path), error=str(exc))
    if client is None:
        return cached
    try:
        response = client.get(
            "/communes", params={"type": "commune-actuelle,arrondissement-municipal", "fields": _FIELDS}
        )
        response.raise_for_status()
        index = MunicipalityIndex.from_geo_api(response.text)
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("municipality_index_unavailable", error=str(exc))
        return cached
    if write_cache:
        try:
            write_text_atomically(path, response.text)
        except OSError as exc:
            log.warning("geography_cache_unwritable", path=str(path), error=str(exc))
    return index


def restore_municipality_index(cache_dir: Path, archive_cache_dir: Path) -> MunicipalityIndex | None:
    """Use the destination cache or restore the archive's snapshot for later exports."""
    index = load_municipality_index(cache_dir)
    if index is not None or cache_dir.resolve() == archive_cache_dir.resolve():
        return index
    index = load_municipality_index(archive_cache_dir)
    if index is None:
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=cache_dir) as directory:
        staged = Path(directory) / _CACHE_NAME
        copy2(archive_cache_dir / _CACHE_NAME, staged)
        staged.replace(cache_dir / _CACHE_NAME)
    return index
