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
from functools import cache
from pathlib import Path
from typing import Any

from resolvekit._core.store.name_index import WHOLE_NAME
from resolvekit._core.util.normalization import TextNormalizer
from resolvekit.builder.pipeline.contribution import GraphContribution, name_row
from resolvekit.builder.sqlite.context import connect_sqlite

try:
    import pycountry as _pycountry
except ImportError:  # pragma: no cover - optional dep
    _pycountry = None  # type: ignore[assignment]

try:
    import yaml as _yaml
except ImportError:  # pragma: no cover - optional dep
    _yaml = None  # type: ignore[assignment]

COUNTRY_ENTITY_TYPE = "geo.country"
_FORMAL_NAMES_YAML_PATH = Path(__file__).parent / "data" / "formal_names.yaml"


@cache
def _load_names() -> dict[str, Any]:
    """Load the names file, cached for the process."""
    if _yaml is None:
        raise ImportError(
            "formal_names enricher requires pyyaml. "
            "Install with: pip install 'resolvekit[data]'"
        )
    from resolvekit.builder.yaml_keys import UniqueKeyLoader

    with _FORMAL_NAMES_YAML_PATH.open("r", encoding="utf-8") as fh:
        return _yaml.load(fh, Loader=UniqueKeyLoader) or {}


@cache
def _load_formal_overrides() -> dict[str, list[str]]:
    """Load formal-name overrides from YAML, cached for the process."""
    overrides = _load_names().get("overrides") or {}
    return {
        str(iso3): [str(name) for name in names] for iso3, names in overrides.items()
    }


@cache
def _load_table_names() -> dict[str, list[str]]:
    """Load the labels of statistical tables from YAML, keyed by iso3."""
    return _load_names().get("table_names") or {}


@cache
def _load_multilingual_overrides() -> dict[str, dict[str, list[str]]]:
    """Load multilingual formal-name overrides from YAML, cached for the process.

    Returns names keyed by iso3, then by lang.
    """
    raw = _load_names().get("multilingual_overrides") or {}
    return {
        str(iso3): {
            str(lang): [str(name) for name in names] for lang, names in lang_map.items()
        }
        for iso3, lang_map in raw.items()
    }


@cache
def _load_whole_names() -> dict[str, dict[str, list[str]]]:
    """Load the names that match only as a whole, keyed by iso3, then by lang."""
    return _load_names().get("whole_names") or {}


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

    overrides = _load_formal_overrides()
    for override in overrides.get(iso3, ()):
        push(override)

    return out


def build_formal_name_contribution(db_path: Path) -> GraphContribution:
    """Compute formal-name alias rows for every country/XXX entity (pure read).

    Returns a ``GraphContribution`` with the alias name rows to insert. The
    pipeline writes them with ``apply_contribution``. Idempotent on re-run because
    INSERT OR IGNORE collides on the ``names`` primary key.
    """
    normalizer = TextNormalizer()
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
        for name in [*names, *_load_table_names().get(iso3, ())]:
            rows.append(
                name_row(entity_id, name, value_norm=normalizer.normalize(name))
            )

        # French and Spanish articles (la, le) are written out in the YAML, so
        # the English "the" rule is off.
        multilingual = _load_multilingual_overrides()
        for lang, lang_names in multilingual.get(iso3, {}).items():
            for name in lang_names:
                rows.append(
                    name_row(
                        entity_id,
                        name,
                        value_norm=normalizer.normalize(name),
                        lang=lang,
                    )
                )

        for lang, whole_names in _load_whole_names().get(iso3, {}).items():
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
            for iso3, name in (_load_names().get("short_names") or {}).items()
            if shown.get(entity_id := f"country/{iso3}", name) != name
        ]
    )


def build_removed_name_contribution(db_path: Path) -> GraphContribution:
    """Compute the rows of ``removed_names`` and their "the" forms (pure read).

    Runs after every step that adds names, so that none of them brings one back.

    Raises:
        ValueError: If a removed name is the one shown for the country, or another
            section of the file adds it.
    """
    normalize = TextNormalizer().normalize
    short_names = _load_names().get("short_names") or {}
    with connect_sqlite(db_path) as conn:
        shown = dict(conn.execute("SELECT entity_id, canonical_name FROM entities"))
    rows: list[dict[str, Any]] = []
    for iso3, by_language in (_load_names().get("removed_names") or {}).items():
        entity_id = f"country/{iso3}"
        if entity_id not in shown:
            continue
        for lang, names in by_language.items():
            added = _load_multilingual_overrides().get(iso3, {}).get(lang, [])
            if lang == "en":
                added = [
                    *_load_formal_overrides().get(iso3, ()),
                    *_load_table_names().get(iso3, ()),
                    short_names.get(iso3, shown[entity_id]),
                ]
            added = [*added, *_load_whole_names().get(iso3, {}).get(lang, ())]
            for name in names:
                if normalize(name) in map(normalize, added):
                    raise ValueError(
                        f"{_FORMAL_NAMES_YAML_PATH.name}: {iso3}: {name!r} is in "
                        "removed_names, and is also the name shown or a name that the "
                        "file adds"
                    )
                rows.extend(
                    {
                        "entity_id": entity_id,
                        "value_norm": normalize(form),
                        "lang": lang,
                    }
                    for form in (_with_the_prefix(name) if lang == "en" else [name])
                )
    return GraphContribution(names_to_delete=rows)


def listed_countries() -> set[str]:
    """Return the entity ID of each country that a section of the names file lists."""
    return {f"country/{iso3}" for names in _load_names().values() for iso3 in names}


def _with_the_prefix(name: str) -> list[str]:
    """Return the name and, unless it starts with "the", ``the X`` as OCHA writes it."""
    if name.split(" ", 1)[0].lower() == "the":
        return [name]
    return [name, f"the {name}"]
