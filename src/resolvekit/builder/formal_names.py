"""Inject formal country names (e.g. "Republic of X", "Kingdom of X") as aliases.

Source datasets mostly carry only short country names, while queries often use
the formal designation. This module takes those from two sources:

1. ``pycountry.country.official_name`` (covers ~173 of 249 countries with
   the modern formal designation, e.g. "Hashemite Kingdom of Jordan").
2. A small overrides table in ``data/formal_names.yaml`` for the few
   countries pycountry leaves blank but that have a well-known formal
   English designation (Australia, Russia, USA, UK, China alternatives,
   etc.).

For every formal name we add, we also emit a "the X" prefixed variant
("the Republic of Albania") because hdx-style sources phrase it that way. The labels
of statistical tables, ``table_names`` in the same file, are added as written.

These names use ``name_kind='alias'`` and ``is_preferred=0`` so the existing
canonical short name (and its preferred flag) is untouched. ``whole_names`` in the same
file lists the names that match only as a whole. They have the kind ``WHOLE_NAME`` and
get no "the" form.

The ``enrich`` pipeline stage (``builder.pipeline.enrich``) runs this on the
staging DB. It can also be run directly on a packaged sqlite file.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Mapping
from functools import cache
from pathlib import Path
from typing import Annotated, Any, NamedTuple

from pydantic import Field

from resolvekit._core.store.name_index import WHOLE_NAME
from resolvekit._core.util.normalization import TextNormalizer, fold_for_match
from resolvekit.builder.pipeline.contribution import GraphContribution, name_row
from resolvekit.builder.shared_names import SHARED_NAMES_YAML, load_shared_names
from resolvekit.builder.source_files import (
    LanguageCode,
    ListedName,
    Name,
    Names,
    NamesByLanguage,
    PackNames,
    SourceFileError,
    SourceModel,
    read_source,
    shared_name_problems,
)
from resolvekit.builder.sqlite.context import connect_sqlite

try:
    import pycountry as _pycountry
except ImportError:  # pragma: no cover - optional dep
    _pycountry = None  # type: ignore[assignment]

COUNTRY_ENTITY_TYPE = "geo.country"
_FORMAL_NAMES_YAML_PATH = Path(__file__).parent / "data" / "formal_names.yaml"

_Iso3 = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


class _Listed(NamedTuple):
    """One name of the file. The names of a section without languages are English."""

    section: str
    iso3: str
    lang: str
    value: str

    @property
    def place(self) -> str:
        return (
            f"{_FORMAL_NAMES_YAML_PATH.name}: {self.section}: {self.iso3}: {self.lang}"
        )


class CountryNames(SourceModel):
    """The sections of ``formal_names.yaml``, by ISO3 code."""

    short_names: dict[_Iso3, Name] = Field(default_factory=dict)
    shown_names: dict[_Iso3, dict[LanguageCode, Name]] = Field(default_factory=dict)
    overrides: dict[_Iso3, Names] = Field(default_factory=dict)
    whole_names: dict[_Iso3, NamesByLanguage] = Field(default_factory=dict)
    removed_names: dict[_Iso3, NamesByLanguage] = Field(default_factory=dict)
    table_names: dict[_Iso3, Names] = Field(default_factory=dict)
    multilingual_overrides: dict[_Iso3, NamesByLanguage] = Field(default_factory=dict)

    def added(self) -> Iterator[_Listed]:
        """Yield each name that the file adds."""
        for iso3, name in self.short_names.items():
            yield _Listed("short_names", iso3, "en", name)
        for iso3, by_language in self.shown_names.items():
            for lang, name in by_language.items():
                yield _Listed("shown_names", iso3, lang, name)
        for section, by_country in (
            ("overrides", self.overrides),
            ("table_names", self.table_names),
        ):
            for iso3, names in by_country.items():
                yield from (_Listed(section, iso3, "en", name) for name in names)
        yield from _by_language("whole_names", self.whole_names)
        yield from _by_language("multilingual_overrides", self.multilingual_overrides)

    def removed(self) -> Iterator[_Listed]:
        """Yield each name that the file removes."""
        return _by_language("removed_names", self.removed_names)


def _by_language(
    section: str, countries: Mapping[str, Mapping[str, tuple[str, ...]]]
) -> Iterator[_Listed]:
    for iso3, languages in countries.items():
        for lang, names in languages.items():
            yield from (_Listed(section, iso3, lang, name) for name in names)


@cache
def load_country_names() -> CountryNames:
    """Read the names file, cached for the process.

    Raises:
        SourceFileError: If the file breaks a rule. It holds every problem found.
    """
    return read_source(_FORMAL_NAMES_YAML_PATH, CountryNames)


def _iso3_from_entity_id(entity_id: str) -> str | None:
    """Return the ISO 3166-1 alpha-3 code embedded in a ``country/XXX`` ID."""
    prefix = "country/"
    if not entity_id.startswith(prefix):
        return None
    suffix = entity_id[len(prefix) :]
    if len(suffix) == 3 and suffix.isalpha() and suffix.isupper():
        return suffix
    return None


def _formal_names_for_iso3(iso3: str) -> list[str]:
    """Return all formal English designations known for an ISO3 country."""
    if _pycountry is None:
        raise ImportError(
            "pycountry is required to ingest formal country names. "
            "Install with: pip install 'resolvekit[data]'"
        )
    out: list[str] = []
    seen: set[str] = set()

    def push(name: str | None) -> None:
        if not name:
            return
        cleaned = name.strip()
        if not cleaned or cleaned in seen:
            return
        seen.add(cleaned)
        out.append(cleaned)

    country = _pycountry.countries.get(alpha_3=iso3)
    if country is not None:
        push(getattr(country, "official_name", None))

    for override in load_country_names().overrides.get(iso3, ()):
        push(override)

    return out


def build_formal_name_contribution(db_path: Path) -> GraphContribution:
    """Compute formal-name alias rows for every country/XXX entity (pure read).

    Returns a ``GraphContribution`` with the alias name rows to insert. The
    pipeline writes them with ``apply_contribution``. Idempotent on re-run because
    INSERT OR IGNORE collides on the ``names`` primary key.
    """
    normalizer = TextNormalizer()
    listed = load_country_names()
    rows: list[dict[str, Any]] = []

    with connect_sqlite(db_path, row_factory=sqlite3.Row) as conn:
        countries = conn.execute(
            "SELECT entity_id FROM entities WHERE entity_type = ?",
            (COUNTRY_ENTITY_TYPE,),
        ).fetchall()

    for row in countries:
        entity_id = str(row["entity_id"])
        iso3 = _iso3_from_entity_id(entity_id)
        if iso3 is None:
            continue

        names = [
            variant
            for name in _formal_names_for_iso3(iso3)
            for variant in _with_the_prefix(name)
        ]
        for name in [*names, *listed.table_names.get(iso3, ())]:
            rows.append(
                name_row(entity_id, name, value_norm=normalizer.normalize(name))
            )

        # French and Spanish articles (la, le) are written out in the YAML, so
        # the English "the" rule is off.
        for lang, lang_names in listed.multilingual_overrides.get(iso3, {}).items():
            for name in lang_names:
                rows.append(
                    name_row(
                        entity_id,
                        name,
                        value_norm=normalizer.normalize(name),
                        lang=lang,
                    )
                )

        for lang, whole_names in listed.whole_names.get(iso3, {}).items():
            rows.extend(
                name_row(
                    entity_id,
                    name,
                    value_norm=normalizer.normalize(name),
                    name_kind=WHOLE_NAME,
                    lang=lang,
                )
                for name in whole_names
            )

    return GraphContribution(names=rows)


def build_short_name_contribution(db_path: Path) -> GraphContribution:
    """Compute the countries whose shown name differs from ``short_names`` (pure read)."""
    normalizer = TextNormalizer()
    with connect_sqlite(db_path) as conn:
        shown = dict(
            conn.execute(
                "SELECT entity_id, canonical_name FROM entities WHERE entity_type = ?",
                (COUNTRY_ENTITY_TYPE,),
            )
        )
    return GraphContribution(
        canonical_names=[
            name_row(
                entity_id,
                name,
                value_norm=normalizer.normalize(name),
                name_kind="canonical",
                is_preferred=1,
            )
            for iso3, name in load_country_names().short_names.items()
            if shown.get(entity_id := f"country/{iso3}", name) != name
        ]
    )


def build_shown_name_contribution(db_path: Path) -> GraphContribution:
    """Compute the rows of ``shown_names``, which are preferred in their language.

    Runs after the step that adds the names of CLDR, because those are preferred too.
    """
    normalizer = TextNormalizer()
    with connect_sqlite(db_path) as conn:
        known = {row[0] for row in conn.execute("SELECT entity_id FROM entities")}
    return GraphContribution(
        names=[
            name_row(
                entity_id,
                name,
                value_norm=normalizer.normalize(name),
                lang=lang,
                is_preferred=1,
            )
            for iso3, by_language in load_country_names().shown_names.items()
            if (entity_id := f"country/{iso3}") in known
            for lang, name in by_language.items()
        ]
    )


def build_removed_name_contribution(db_path: Path) -> GraphContribution:
    """Compute the rows of ``removed_names`` and their "the" forms (pure read).

    Runs after every step that adds names, so that none of them brings one back.

    Raises:
        SourceFileError: If a removed name is the one shown for the country, or another
            section of the file adds it.
    """
    with connect_sqlite(db_path) as conn:
        shown = dict(conn.execute("SELECT entity_id, canonical_name FROM entities"))
    if problems := _contradictions(shown):
        raise SourceFileError(problems)
    return GraphContribution(
        names_to_delete=[
            {"entity_id": entity_id, "lang": lang, "value_norm": value_norm}
            for entity_id, lang, value_norm in _removed_rows()
            if entity_id in shown
        ]
    )


def country_name_problems(
    packs: PackNames, *, added_countries: Mapping[str, str]
) -> tuple[list[str], list[str]]:
    """Compare the names file with a pack that it is about to change.

    Args:
        packs: The records and names of the pack.
        added_countries: The name of each country that the build adds to it, by entity ID.

    Returns:
        The mistakes, and remarks that may point to one.
    """
    names = load_country_names()
    shown = {**added_countries, **packs.labels}
    file = _FORMAL_NAMES_YAML_PATH.name
    unknown = dict.fromkeys(
        f"{file}: {one.section}: {one.iso3}: no pack has country/{one.iso3}. "
        "Correct the ISO3 code"
        for one in (*names.added(), *names.removed())
        if f"country/{one.iso3}" not in shown
    )
    normalize = TextNormalizer().normalize
    removed = {*_removed_rows()}
    taken = shared_name_problems(
        [
            ListedName(one.place, f"country/{one.iso3}", one.value)
            for one in names.added()
        ],
        packs,
        file=SHARED_NAMES_YAML.name,
        shared=load_shared_names().names,
        normalizers=[normalize],
        # The file can list only countries with an ISO3 code, so only they can share.
        is_rival=lambda _, other: _iso3_from_entity_id(other) is not None,
        how_to_undo=lambda _: "list it in removed_names",
        removed=removed,
    )
    remarks = []
    for one in names.removed():
        norm = normalize(one.value)
        languages = {
            row[1]
            for row in packs.names.get(fold_for_match(norm), ())
            if row[0] == f"country/{one.iso3}" and row[2] == norm and row not in removed
        }
        if languages:
            remarks.append(
                f"{one.place}: country/{one.iso3} also has {one.value!r} in "
                f"{', '.join(sorted(languages))}, where it stays. List it there to "
                "remove it"
            )
    return [*unknown, *_contradictions(shown), *taken], remarks


def _contradictions(shown: Mapping[str, str]) -> list[str]:
    """Report each removed name that the file adds, or that is shown for the country.

    Args:
        shown: The name shown for each entity in the database, by ID.
    """
    names = load_country_names()
    normalize = TextNormalizer().normalize
    added = {(one.iso3, one.lang, normalize(one.value)): one for one in names.added()}
    problems = []
    for one in names.removed():
        entity_id = f"country/{one.iso3}"
        if entity_id not in shown:
            continue
        norm = normalize(one.value)
        if other := added.get((one.iso3, one.lang, norm)):
            problems.append(
                f"{one.place}: {one.value!r} is also in {other.section}. Delete it from "
                "one of the two"
            )
        elif (
            one.lang == "en"
            and one.iso3 not in names.short_names
            and norm == normalize(shown[entity_id])
        ):
            problems.append(
                f"{one.place}: {one.value!r} is the name shown for {entity_id}. Give "
                "another one in short_names, or delete it here"
            )
    return problems


def _removed_rows() -> Iterator[tuple[str, str, str]]:
    """Yield the entity ID, language and normalized form of each name to remove."""
    normalize = TextNormalizer().normalize
    for one in load_country_names().removed():
        forms = _with_the_prefix(one.value) if one.lang == "en" else [one.value]
        for form in forms:
            yield f"country/{one.iso3}", one.lang, normalize(form)


def _with_the_prefix(name: str) -> list[str]:
    """Return the name and, unless it starts with "the", ``the X`` as OCHA writes it."""
    if name.split(" ", 1)[0].lower() == "the":
        return [name]
    return [name, f"the {name}"]
