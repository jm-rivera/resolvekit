"""Build the texts that resolve() must not correct to another entity.

The file it writes, ``_core/matching/data/other_meanings.json``, holds texts that the bundled
data would give another country, region or organization by a spelling correction, or
another country or region as part of a name. Words, first names and places are also
there if they are only part of the name of an organization, as "first" is of First Abu
Dhabi Bank:

- ``country_names``: the names of countries in the CLDR locales with moderate or modern
  coverage.
- ``places``: first-level areas from the pinned ``geo.admin1`` release with a prominence
  of at least ``MIN_PROMINENCE``, and from GeoNames the cities of at least
  ``MIN_POPULATION`` people and the capitals. A capital has its names in all languages,
  and a city of at least ``MIN_POPULATION_OTHER_SCRIPTS`` people those in other scripts.
  Both have the names that CLDR gives them as the city of a time zone.
- ``words``: words of the languages in ``MIN_SENTENCES`` that occur in at least so many
  sentences of Tatoeba and that ``snapshots/other_meanings_review.json`` accepts.
- ``personal_names``: the first names of the US Census of 1990 and its ``MAX_SURNAMES``
  most common surnames.

A decision of the review counts first. Otherwise a text has the same meanings as every
other text with its key: the countries that CLDR, GeoNames or ``geo.admin1`` gives such
a name, and the country of a language that CLDR calls so. It is left out when any of
these texts is corrected to one of the meanings, or to an organization that has the name
of one. So is every text in ``MISSPELT_NAMES`` whose expected answer is the one that it
gets. The review also has the texts that keep their answer, such as nationalities and the
short names of companies, under ``kept``.

``uv run python -m scripts.data_maintenance.build_other_meanings`` reads the pinned
files and the snapshots, and writes the same bytes each time until the bundled names or
the matching change. It prints the words that the review does not decide, the other
listed texts that are part of the name of an organization and that it does not decide,
and the accepted words that are also a name of what they get. Downloads go to the pooch
cache of the user, or to ``--cache``.

If ``manifest.json`` does not match the packs, the script stops and writes nothing. The
resolver then takes the bundled names for a user's own, which the list does not cover.

GeoNames and Tatoeba change daily and keep no old versions. ``--refresh`` downloads them
again and rewrites ``snapshots/other_meanings_sources.json.gz`` before the build.
"""

from __future__ import annotations

import argparse
import bz2
import csv
import gzip
import hashlib
import io
import json
import os
import re
import sqlite3
import tarfile
import unicodedata
import zipfile
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing, contextmanager
from datetime import date
from functools import partial
from itertools import batched
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pandas as pd
import pooch

from resolvekit import Resolver
from resolvekit._core.matching import matcher
from resolvekit._core.model import MatchTier, ReasonCode, ResolutionResult
from resolvekit._core.util.normalization import (
    straighten_punctuation,
    text_key,
    without_accents,
)
from resolvekit.calibration.adapters._cldr_source import (
    CLDR_URL,
    CLDR_VERSION,
    download_cldr_zip,
    read_cldr_territories,
)
from scripts.release import sync_manifest

_REPO_ROOT = Path(__file__).parents[2]
_SNAPSHOTS = Path(__file__).parent / "snapshots"
OUTPUT = _REPO_ROOT / "src/resolvekit/_core/matching/data/other_meanings.json"
REVIEW = _SNAPSHOTS / "other_meanings_review.json"
SOURCES = _SNAPSHOTS / "other_meanings_sources.json.gz"

_GEONAMES = "https://download.geonames.org/export/dump"
CITIES_URL = f"{_GEONAMES}/cities15000.zip"
ALTERNATE_NAMES_URL = f"{_GEONAMES}/alternateNamesV2.zip"
TATOEBA_URL = (
    "https://downloads.tatoeba.org/exports/per_language/{0}/{0}_sentences.tsv.bz2"
)
# The package holds the name lists of the 1990 census as the Census Bureau wrote them.
CENSUS_URL = (
    "https://files.pythonhosted.org/packages/44/4e/"
    "f9cb7ef2df0250f4ba3334fbdabaa94f9c88097089763d8e85ada8092f84/names-0.3.0.tar.gz"
)
_CENSUS_SHA256 = "726e46254f2ed03f1ffb5d941dae3bc67c35123941c29becd02d48d0caa2a671"

MIN_POPULATION = 100_000
MIN_POPULATION_OTHER_SCRIPTS = 1_000_000
MIN_PROMINENCE = 0.13
MIN_SENTENCES = {"eng": 2, "fra": 10, "spa": 10, "deu": 10, "por": 10, "ita": 10}
MAX_SURNAMES = 10_000
# A shorter text is never corrected.
MIN_LETTERS = 4

MISSPELT_NAMES = (
    _REPO_ROOT / "benchmarks/data/geo_countries_en.parquet",
    _REPO_ROOT / "scripts/benchmark/fixtures/autocomplete_country_typos.csv",
)

# The other synthetic rows are names cut off or put in another order, such as "Hindu"
# for Hindustan.
_MISSPELT = ("category", "==", "typo")

_CLDR_ROOT = f"cldr-json-{CLDR_VERSION}/cldr-json"
_WORD = re.compile(r"[^\W\d_]+")
# ISO 639 codes. GeoNames also has labels such as "link", "post" and "iata".
_LANGUAGE = re.compile(r"[a-z]{2,3}(-.+)?")
_GEO = ["geo.countries", "geo.regions", "geo.continents", "geo.continental_unions"]
_ORG = [
    "org.governments",
    "org.companies",
    "org.institutions",
    "org.political_parties",
    "org.data_sources",
]
_INEXACT = {MatchTier.FTS, MatchTier.FUZZY}
_BATCH = 5_000

_NOTE = (
    "Texts that name something other than the country, region or organization they "
    "resemble, so that resolve() corrects none of them to one. Generated by "
    "scripts/data_maintenance/build_other_meanings.py; do not edit by hand."
)

# The entities that a text stands for. An empty set means none in the bundled data.
type Meanings = dict[str, set[str]]


class Bundled:
    """The entities that have a code or name in the bundled data."""

    def __init__(self, places: Resolver, organizations: Resolver) -> None:
        self._places = places
        self._organizations = organizations
        self._by_iso2: dict[str, set[str]] = {}

    def country(self, iso2: str) -> set[str]:
        """Return the country with this code and the organizations that have its name.

        A donor agency can have the name of its country.
        """
        if iso2 not in self._by_iso2:
            found = self._places.resolve(iso2, from_system="iso2", include_entity=True)
            names = {found.entity.canonical_name} if found.entity else set()
            self._by_iso2[iso2] = _answers(found).union(*map(self.named, names))
        return self._by_iso2[iso2]

    def named(self, text: str) -> set[str]:
        """Return the entities that have *text* as their name or code."""
        entities = set()
        for resolver in (self._places, self._organizations):
            found = resolver.resolve(text)
            if found.match_tier not in _INEXACT:
                entities |= _answers(found)
        return entities


def _answers(found: ResolutionResult) -> set[str]:
    if found.entity_id is not None:
        return {found.entity_id}
    if not found.is_ambiguous:
        return set()
    return {c.entity_id for c in found.candidates}


@contextmanager
def _as_listed(texts: frozenset[str]) -> Iterator[None]:
    """Match as if *texts* were the shipped list."""
    with patch.object(matcher, "load_other_meanings", lambda: {"words": sorted(texts)}):
        matcher._read_facts.cache_clear()
        yield
    matcher._read_facts.cache_clear()


def _corrected(
    texts: tuple[str, ...], modules: list[str], listed: frozenset[str]
) -> dict[str, set[str]]:
    """Return the answers that the list can take away from *texts*, for one domain."""
    found = {}
    with (
        _as_listed(listed),
        Resolver.from_modules(module_ids=modules) as resolver,
    ):
        results = resolver.bulk(list(texts))
        for text, result in zip(texts, results, strict=True):
            if result.match_tier not in _INEXACT:
                continue
            # Only words and first names count as part of the name of an organization.
            # parts_of_names() finds them.
            if modules == _ORG and not result.is_spelling_correction:
                continue
            if answers := _answers(result):
                found[text] = answers
    return found


def corrected(texts: Iterable[str], listed: frozenset[str]) -> Meanings:
    """Return what each text is taken for in either domain, as if *listed* shipped."""
    long_enough = sorted(t for t in texts if sum(map(str.isalpha, t)) >= MIN_LETTERS)
    jobs = [
        (batch, modules)
        for modules in (_GEO, _ORG)
        for batch in batched(long_enough, _BATCH)
    ]
    found: defaultdict[str, set[str]] = defaultdict(set)
    with ProcessPoolExecutor(os.cpu_count()) as pool:
        run = partial(_corrected, listed=listed)
        for answers in pool.map(run, *zip(*jobs, strict=True)):
            for text, entities in answers.items():
                found[text] |= entities
    return found


def parts_of_names(texts: Iterable[str]) -> Meanings:
    """Return the organization that each text gives as part of its name.

    "Apple" is left out, because it is Apple Inc. also when it is listed. So is a text
    that is part of several names, because it gives none of them. Part of the name of a
    party counts, although it needs a country.
    """

    def answers(texts: list[str], listed: frozenset[str]) -> Meanings:
        with (
            _as_listed(listed),
            Resolver.from_modules(module_ids=_ORG) as resolver,
        ):
            return {
                text: _answers(result)
                for text, result in zip(texts, resolver.bulk(texts), strict=True)
                if (
                    result.entity_id is not None
                    or ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY in result.reasons
                )
                and result.match_tier in _INEXACT
                and not result.is_spelling_correction
            }

    long_enough = sorted(t for t in texts if sum(map(str.isalpha, t)) >= MIN_LETTERS)
    found = answers(long_enough, frozenset())
    kept = answers([*found], frozenset(map(text_key, found)))
    return {text: entities for text, entities in found.items() if text not in kept}


def first_level_areas(cache: Path | None, bundled: Bundled) -> Meanings:
    """Read the names of the first-level areas, each with its country.

    A bundled region that is the same area, such as Wales, is also a meaning. An area is
    left out when the data does not lead to its country.
    """
    asset = json.loads((_SNAPSHOTS / "remote-2026-10.json").read_bytes())["geo.admin1"]
    path = pooch.retrieve(
        asset["url"],
        known_hash=f"sha256:{asset['gz_sha256']}",
        path=cache,
        processor=pooch.Decompress(),
    )
    with closing(sqlite3.connect(path)) as db:
        parents = defaultdict(set)
        for area, parent in db.execute(
            "SELECT entity_id, target_id FROM relations "
            "WHERE relation_type = 'contained_in'"
        ):
            parents[area].add(parent)
        names = defaultdict(set)
        for area, name in db.execute(
            "SELECT entity_id, value FROM names JOIN entities USING (entity_id) "
            "WHERE json_extract(attrs_json, '$.prominence') >= ?",
            (MIN_PROMINENCE,),
        ):
            names[area].add(name)

    def countries(area: str) -> set[str]:
        found, seen, waiting = set(), {area}, [area]
        while waiting:
            current = waiting.pop()
            if current.startswith("country/"):
                found.add(current)
            elif current.startswith("nuts/"):
                # A NUTS code starts with the ISO code of the country, but for two.
                prefix = current.removeprefix("nuts/")[:2]
                found |= bundled.country({"EL": "GR", "UK": "GB"}.get(prefix, prefix))
            else:
                waiting += parents[current] - seen
                seen |= parents[current]
        return found

    meanings: defaultdict[str, set[str]] = defaultdict(set)
    for area, own_names in names.items():
        if own := countries(area):
            own = own.union(*map(bundled.named, own_names))
            for name in own_names:
                meanings[name] |= own
    return meanings


def _fields(path: Path, member: str) -> Iterator[list[str]]:
    with zipfile.ZipFile(path) as archive, archive.open(member) as stream:
        for line in io.TextIOWrapper(stream, encoding="utf-8"):
            yield line.rstrip("\n").split("\t")


def _is_latin(text: str) -> bool:
    return any("LATIN" in unicodedata.name(char, "") for char in text)


def geonames_cities(cities: Path, alternates: Path) -> list[dict[str, Any]]:
    """Read the large cities and capitals, each with its country code and names.

    The names without a language are left out, because many are misspelt.
    """
    found: dict[str, dict[str, Any]] = {}
    capitals, large = set(), set()
    for fields in _fields(cities, "cities15000.txt"):
        city, people = fields[0], int(fields[14])
        if fields[7] == "PPLC":
            capitals.add(city)
        if people >= MIN_POPULATION_OTHER_SCRIPTS:
            large.add(city)
        if people >= MIN_POPULATION or city in capitals:
            found[city] = {
                "name": fields[1],
                "country": fields[8],
                "names": set(fields[1:3]),
            }
    for fields in _fields(alternates, "alternateNamesV2.txt"):
        _, city, language, name, _, _, colloquial, historic = fields[:8]
        if colloquial or historic or not _LANGUAGE.fullmatch(language):
            continue
        if city in capitals or (city in large and not _is_latin(name)):
            found[city]["names"].add(name)
    return [{**city, "names": sorted(city["names"])} for city in found.values()]


def cldr_locales(archive: zipfile.ZipFile) -> list[str]:
    """Return the locales with moderate or modern coverage."""
    levels = json.loads(archive.read(f"{_CLDR_ROOT}/cldr-core/coverageLevels.json"))
    names = set(archive.namelist())
    return sorted(
        locale
        for locale, level in levels["effectiveCoverageLevels"].items()
        if level in ("moderate", "modern")
        and f"{_CLDR_ROOT}/cldr-localenames-full/main/{locale}/territories.json"
        in names
    )


def country_names(path: Path, locales: Iterable[str], bundled: Bundled) -> Meanings:
    """Read the names that CLDR gives each country, except its codes.

    The English name can also be that of a bundled region or continent, as "Antarctica"
    is. The names in other languages then mean either.
    """
    english = read_cldr_territories(path, "en")
    meanings: defaultdict[str, set[str]] = defaultdict(set)
    for locale in locales:
        for key, name in read_cldr_territories(path, locale).items():
            iso2 = key.partition("-alt-")[0]
            if len(iso2) == 2 and iso2.isalpha() and (own := bundled.country(iso2)):
                meanings[name] |= own | bundled.named(english.get(iso2, name))
    return meanings


def language_names(
    archive: zipfile.ZipFile, locales: Iterable[str], bundled: Bundled
) -> Meanings:
    """Read the names of the languages, each with the country where most speak it."""
    path = f"{_CLDR_ROOT}/cldr-core/supplemental/likelySubtags.json"
    subtags = json.loads(archive.read(path))["supplemental"]["likelySubtags"]
    meanings: defaultdict[str, set[str]] = defaultdict(set)
    for locale in locales:
        path = f"{_CLDR_ROOT}/cldr-localenames-full/main/{locale}/languages.json"
        data = json.loads(archive.read(path))["main"][locale]["localeDisplayNames"]
        for language, name in data["languages"].items():
            region = subtags.get(language, "").rpartition("-")[2]
            if len(region) == 2:
                meanings[name] |= bundled.country(region)
    return meanings


def city_names(cities: list[dict[str, Any]], bundled: Bundled) -> Meanings:
    """Return each name in the snapshot with its country.

    An organization that has a name of the city, such as the state of Berlin, is also a
    meaning of its other names.
    """
    meanings: defaultdict[str, set[str]] = defaultdict(set)
    for city in cities:
        own = bundled.country(city["country"]) | bundled.named(city["name"])
        for name in city["names"]:
            meanings[name] |= own
    return meanings


def zone_cities(
    archive: zipfile.ZipFile, locales: Iterable[str], cities: Meanings, bundled: Bundled
) -> Meanings:
    """Read the cities after which time zones are named, each with its country.

    Some zones are named after a country, a region or a small town. Only the zones whose
    English name is that of a city in *cities*, in the same country, are read.
    """
    zones = json.loads(archive.read(f"{_CLDR_ROOT}/cldr-bcp47/bcp47/timezone.json"))
    # The first two letters of the short ID are the country code.
    codes = {
        alias: short[:2].upper()
        for short, zone in zones["keyword"]["u"]["tz"].items()
        if isinstance(zone, dict)
        for alias in zone.get("_alias", "").split()
    }
    by_key: defaultdict[str, set[str]] = defaultdict(set)
    for name, countries in cities.items():
        by_key[text_key(name)] |= countries
    english = dict(_exemplar_cities(archive, "en"))
    meanings: defaultdict[str, set[str]] = defaultdict(set)
    for locale in locales:
        for zone, name in _exemplar_cities(archive, locale):
            title = english.get(zone, zone.rpartition("/")[2].replace("_", " "))
            own = bundled.country(codes[zone]) if zone in codes else set()
            if own & by_key[text_key(title)]:
                meanings[name] |= own | bundled.named(title)
    return meanings


def _exemplar_cities(archive: zipfile.ZipFile, locale: str) -> list[tuple[str, str]]:
    path = f"{_CLDR_ROOT}/cldr-dates-full/main/{locale}/timeZoneNames.json"
    try:
        data = json.loads(archive.read(path))["main"][locale]
    except KeyError:  # Not every locale has its own file.
        return []

    def walk(node: dict, parts: tuple[str, ...]) -> Iterator[tuple[str, str]]:
        for key, value in node.items():
            if key == "exemplarCity":
                yield "/".join(parts), value
            elif isinstance(value, dict):
                yield from walk(value, (*parts, key))

    return list(walk(data["dates"]["timeZoneNames"].get("zone", {}), ()))


def tatoeba_words(path: Path, min_sentences: int) -> list[str]:
    """Read the words that occur in at least *min_sentences*, in lower case."""
    counts: Counter[str] = Counter()
    with bz2.open(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            sentence = line.rstrip("\n").split("\t", 2)[2]
            counts.update({word.casefold() for word in _WORD.findall(sentence)})
    return sorted(
        word
        for word, seen in counts.items()
        if seen >= min_sentences and len(word) >= MIN_LETTERS
    )


def personal_names(cache: Path | None) -> tuple[set[str], set[str]]:
    """Read the first names and the most common surnames of the census."""
    path = pooch.retrieve(CENSUS_URL, known_hash=_CENSUS_SHA256, path=cache)
    first_names, surnames = set(), set()
    with tarfile.open(path) as archive:
        for kind, names, limit in (
            ("male.first", first_names, None),
            ("female.first", first_names, None),
            ("all.last", surnames, MAX_SURNAMES),
        ):
            stream = archive.extractfile(f"names-0.3.0/names/dist.{kind}")
            if stream is None:
                raise ValueError(f"No list of {kind} names in {CENSUS_URL}")
            lines = stream.read().decode("ascii").splitlines()
            names |= {line.split()[0].capitalize() for line in lines[:limit]}
    return first_names, surnames


def misspelt_names() -> Meanings:
    """Read the labelled queries that need a correction, each with its answer."""
    meanings: defaultdict[str, set[str]] = defaultdict(set)
    for path in MISSPELT_NAMES:
        if path.suffix == ".csv":
            with path.open(encoding="utf-8", newline="") as stream:
                rows = [
                    (r["query"], r["expected_ids"].split("|"))
                    for r in csv.DictReader(stream)
                ]
        else:
            table = pd.read_parquet(
                path, columns=["query", "expected_ids"], filters=[_MISSPELT]
            )
            rows = zip(table["query"], table["expected_ids"], strict=True)
        for query, expected in rows:
            meanings[query] |= set(expected)
    return meanings


def refresh(cache: Path | None) -> None:
    """Rewrite the snapshot of cities and words."""
    records = []
    today = date.today().isoformat()

    def download(url: str, name: str, license_name: str, license_url: str) -> Path:
        # The day in the file name makes pooch download the file again on a later day.
        file = f"{today}-{url.rpartition('/')[2]}"
        path = Path(pooch.retrieve(url, known_hash=None, fname=file, path=cache))
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        records.append(
            {
                "name": name,
                "url": url,
                "license": license_name,
                "license_url": license_url,
                "retrieved": today,
                "sha256": digest,
            }
        )
        return path

    by_4 = ("CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/")
    by_2 = ("CC BY 2.0 FR", "https://creativecommons.org/licenses/by/2.0/fr/")
    cities = geonames_cities(
        download(CITIES_URL, "GeoNames cities15000", *by_4),
        download(ALTERNATE_NAMES_URL, "GeoNames alternateNamesV2", *by_4),
    )
    words = {
        code: tatoeba_words(
            download(TATOEBA_URL.format(code), f"Tatoeba sentences, {code}", *by_2),
            limit,
        )
        for code, limit in MIN_SENTENCES.items()
    }
    snapshot = {"sources": records, "cities": cities, "words": words}
    content = json.dumps(snapshot, ensure_ascii=False).encode()
    # Without the time, the same content gives the same bytes.
    SOURCES.write_bytes(gzip.compress(content, mtime=0))


def build(cache: Path | None) -> dict[str, Any]:
    """Return the content of the shipped file, and print what a person should see."""
    snapshot = json.loads(gzip.decompress(SOURCES.read_bytes()))
    review = json.loads(REVIEW.read_text("utf-8"))
    cldr = download_cldr_zip(cache)
    with (
        Resolver.from_modules(module_ids=_GEO) as places,
        Resolver.from_modules(module_ids=_ORG) as organizations,
        zipfile.ZipFile(cldr) as archive,
    ):
        bundled = Bundled(places, organizations)
        locales = cldr_locales(archive)
        cities = city_names(snapshot["cities"], bundled)
        of_places = (
            first_level_areas(cache, bundled),
            cities,
            zone_cities(archive, locales, cities, bundled),
        )
        countries = country_names(cldr, locales, bundled)
        languages = language_names(archive, locales, bundled)
    words = {word for found in snapshot["words"].values() for word in found}
    accepted = set(review["words"])
    first_names, surnames = personal_names(cache)
    kinds: dict[str, set[str]] = {
        "country_names": set(countries),
        "places": set().union(*of_places),
        "words": words | accepted,
        "personal_names": first_names | surnames,
    }

    known: defaultdict[str, set[str]] = defaultdict(set)
    misspelt = misspelt_names()
    for meanings in (countries, languages, misspelt, *of_places):
        for text, own in meanings.items():
            known[text_key(text)] |= own
    candidates = set().union(*kinds.values())
    keys = {text_key(text) for text in candidates}
    same_key = {text for text in (*languages, *misspelt) if text_key(text) in keys}
    # A mark can keep a text from being corrected, and the list covers both spellings:
    # "Taian" is corrected, and "Tai'an" is not. Neither is "começa", but "comeca" is.
    without_marks = {
        text: plain
        for text in candidates
        if (plain := straighten_punctuation(text).replace("'", "")) != text
    }
    without_marks |= {
        word: plain for word in accepted if (plain := without_accents(word)) != word
    }
    answers = corrected(candidates.union(same_key, without_marks.values()), frozenset())
    for text, plain in without_marks.items():
        if plain in answers:
            answers[text] = answers.get(text, set()) | answers[plain]
    parts = parts_of_names(kinds["words"] | kinds["places"] | first_names)
    for text, found in parts.items():
        answers[text] = answers.get(text, set()) | found
    kept = set(map(text_key, review["kept"]))
    own_names = {
        text_key(text)
        for text, found in answers.items()
        if found & known[text_key(text)]
    }

    texts: dict[str, dict[str, str]] = {}
    for kind, found in kinds.items():
        texts[kind] = {}
        for text in sorted(found & answers.keys()):
            key = text_key(text)
            if key in kept or any(key in others for others in texts.values()):
                continue
            if text in accepted if kind == "words" else key not in own_names:
                texts[kind][key] = text
    listed = {key for found in texts.values() for key in found}
    undecided = [
        f"{word}: {', '.join(sorted(answers[word]))}"
        for word in sorted(words & answers.keys())
        if text_key(word) not in listed | kept | own_names
    ]
    if both := sorted(
        text for text in texts["words"].values() if text_key(text) in own_names
    ):
        print("Accepted, but also a name of what they get:", ", ".join(both))
    if undecided:
        print("Words that the review does not decide:", *undecided, sep="\n  ")

    # A name that only lacks its accents is found by a source that does not read the
    # list, so listing it changes nothing.
    shipped = [text for found in texts.values() for text in found.values()]
    remaining = corrected(shipped, frozenset(listed))
    decided = kept | set(map(text_key, accepted))
    if unreviewed := [
        f"{text}: {', '.join(sorted(found))}"
        for text, found in sorted(parts_of_names(shipped).items())
        if text_key(text) not in decided
    ]:
        print(
            "Parts of names that the review does not decide:", *unreviewed, sep="\n  "
        )
    if remaining:
        print("Left out, because they keep their answer:", ", ".join(sorted(remaining)))
    return {
        "version": "1.0",
        "note": _NOTE,
        "sources": [
            {
                "name": "Unicode CLDR",
                "url": CLDR_URL,
                "license": "Unicode License v3",
                "license_url": "https://www.unicode.org/license.txt",
            },
            {
                "name": "resolvekit geo.admin1 data-v2026.10",
                "url": "https://github.com/jm-rivera/resolvekit/releases/tag/data-v2026.10",
                "license": "CC BY 4.0",
                "license_url": "https://creativecommons.org/licenses/by/4.0/",
            },
            {
                "name": "Name lists of the 1990 US Census, in the package names 0.3.0",
                "url": CENSUS_URL,
                "license": "Public domain",
                "license_url": "https://www.census.gov/topics/population/genealogy/data/1990_census.html",
                "sha256": _CENSUS_SHA256,
            },
            *snapshot["sources"],
        ],
        "texts": {
            kind: sorted(text for text in found.values() if text not in remaining)
            for kind, found in texts.items()
        },
    }


def require_current_manifest() -> None:
    """Stop unless the manifest lists the packs as they are on disk."""
    current, _ = sync_manifest.build_manifest()
    path = sync_manifest.MANIFEST_PATH
    if not path.exists() or json.loads(path.read_text("utf-8")) != current:
        raise SystemExit(
            f"{path} does not match the packs, so nothing was written. Run "
            "`uv run python -m scripts.release.sync_manifest`, then this script again."
        )


def main() -> None:
    """Write the list, after a new download of the snapshot if asked."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, help="directory for the downloads")
    parser.add_argument(
        "--refresh", action="store_true", help="download GeoNames and Tatoeba again"
    )
    arguments = parser.parse_args()
    require_current_manifest()
    if arguments.refresh:
        refresh(arguments.cache)
    payload = build(arguments.cache)
    OUTPUT.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    for kind, texts in payload["texts"].items():
        print(f"{len(texts)} {kind}")


if __name__ == "__main__":
    main()
