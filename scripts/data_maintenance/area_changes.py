"""Corrections to the areas of the optional packs, which ``replay_remote`` applies.

``snapshots/first-level-areas-2027-01.json`` has the areas that the packs lacked, and
``snapshots/area-links-2027-01.csv`` the links that were out of date.
"""

import json
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

from resolvekit._core.linking.retired import retired_ids
from resolvekit._core.util.normalization import TextNormalizer
from resolvekit._packs.geo.pack import GEO_NORMALIZATION_PROFILE

# Territories whose link to their country the pack of countries lacks.
_TERRITORIES = {
    "country/ALA": "country/FIN",
    "country/BES": "country/NLD",
    "country/CYM": "country/GBR",
    "country/MNP": "country/USA",
    "country/PRI": "country/USA",
    "country/SJM": "country/NOR",
    "country/VIR": "country/USA",
}


def _normalizer() -> TextNormalizer:
    return TextNormalizer(GEO_NORMALIZATION_PROFILE)


def rename_subdivision_codes(database: Path) -> None:
    """Move the ISO 3166-2 codes from ``iso2`` to their own system.

    ``iso2`` is for countries, which these packs lack.
    """
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "INSERT OR IGNORE INTO codes"
            " SELECT entity_id, 'iso3166_2', value, value_norm"
            " FROM codes WHERE system = 'iso2' AND value LIKE '%-%'"
        )
        db.execute("DELETE FROM codes WHERE system = 'iso2'")


def add_areas(database: Path, areas: Sequence[Mapping[str, Any]]) -> None:
    """Add first-level *areas* to *database*. The first English name is the canonical one."""
    normalize = _normalizer().normalize
    with closing(sqlite3.connect(database)) as db, db:
        for area in areas:
            key, names = area["entity_id"], area["names"]
            shown = names["en"][0]
            attributes = {
                "admin_level": 1,
                "centroid_lat": str(area["latitude"]),
                "centroid_lon": str(area["longitude"]),
                "source": "wikidata",
            }
            db.execute(
                "INSERT INTO entities VALUES (?, 'geo.admin1', ?, ?, NULL, NULL, ?)",
                (key, shown, normalize(shown), json.dumps(attributes)),
            )
            item = key.removeprefix("wikidataId/")
            codes = {"dcid": key, "wikidata": item}
            if "iso3166_2" in area:
                codes["iso3166_2"] = area["iso3166_2"]
            add_codes(db, {(key, system): value for system, value in codes.items()})
            db.executemany(
                "INSERT OR IGNORE INTO names VALUES (?, ?, ?, ?, ?, '', ?)",
                [
                    (key, kind, name, normalize(name), lang, kind == "canonical")
                    for lang, values in names.items()
                    for name in values
                    for kind in [
                        "canonical" if name == shown and lang == "en" else "alias"
                    ]
                ],
            )
            db.execute(
                "INSERT INTO relations VALUES (?, 'contained_in', ?, NULL, NULL)",
                (key, area["country"]),
            )


def add_codes(db: sqlite3.Connection, codes: Mapping[tuple[str, str], str]) -> None:
    """Add *codes*, which are by entity ID and system, in place of older ones."""
    db.executemany(
        "INSERT OR REPLACE INTO codes VALUES (?, ?, ?, ?)",
        [
            (key, system, value, value.casefold())
            for (key, system), value in codes.items()
        ],
    )


def correct_area_codes(databases: Sequence[Path], codes: Mapping[str, str]) -> None:
    """Give each ISO 3166-2 code of *codes*, by entity ID, to that place alone."""
    for database in databases:
        with closing(sqlite3.connect(database)) as db, db:
            db.executemany(
                "DELETE FROM codes WHERE system = 'iso3166_2' AND value = ?",
                [(code,) for code in codes.values()],
            )
            held = {key for (key,) in db.execute("SELECT entity_id FROM entities")}
            add_codes(
                db,
                {
                    (key, "iso3166_2"): code
                    for key, code in codes.items()
                    if key in held
                },
            )


def correct_labels(databases: Sequence[Path], labels: Mapping[str, str]) -> None:
    """Replace the wrong canonical names of *labels*.

    Raises:
        ValueError: If no database has one of the IDs.
    """
    normalize = _normalizer().normalize
    missing = set(labels)
    for database in databases:
        with closing(sqlite3.connect(database)) as db, db:
            for key, label in labels.items():
                found = db.execute(
                    "SELECT canonical_name_norm FROM entities WHERE entity_id = ?",
                    (key,),
                ).fetchone()
                if found is None:
                    continue
                missing.discard(key)
                norm = normalize(label)
                db.execute(
                    "UPDATE entities SET canonical_name = ?, canonical_name_norm = ?"
                    " WHERE entity_id = ?",
                    (label, norm, key),
                )
                db.execute(
                    "DELETE FROM names WHERE entity_id = ?"
                    " AND (value_norm = ? OR name_kind = 'canonical')",
                    (key, *found),
                )
                db.execute(
                    "INSERT INTO names VALUES (?, 'canonical', ?, ?, 'en', '', 1)",
                    (key, label, norm),
                )
    if missing:
        raise ValueError(f"Labels of unknown places: {sorted(missing)}")


def drop_page_names(database: Path) -> None:
    """Drop the names that are titles of Wikipedia templates and categories."""
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "DELETE FROM names WHERE value LIKE 'Template:%' OR value LIKE 'Category:%'"
        )


def merge_retired(databases: Sequence[Path]) -> None:
    """Remove the retired areas of *databases*, which have a second record there.

    The record that stays takes the names, the codes of systems where it has none, and
    the links from and to the retired one.
    """
    table = {old: row.replacement for old, row in retired_ids().items() if row.module}
    for database in databases:
        with closing(sqlite3.connect(database)) as db, db:
            held = {key for (key,) in db.execute("SELECT entity_id FROM entities")}
            for old, new in table.items():
                if old in held:
                    db.execute(
                        """INSERT OR IGNORE INTO codes
                           SELECT ?, system, value, value_norm FROM codes
                           WHERE entity_id = ?""",
                        (new, old),
                    )
                    db.execute(
                        """INSERT OR IGNORE INTO names
                           SELECT ?, iif(name_kind = 'canonical', 'alias', name_kind),
                                  value, value_norm, lang, script, 0
                           FROM names AS name
                           WHERE entity_id = ? AND NOT EXISTS (
                               SELECT 1 FROM names WHERE entity_id = ?
                               AND value_norm = name.value_norm AND lang = name.lang
                           )""",
                        (new, old, new),
                    )
                db.execute(
                    "UPDATE OR IGNORE relations SET target_id = ?"
                    " WHERE target_id = ? AND entity_id != ?",
                    (new, old, new),
                )
                db.execute("DELETE FROM relations WHERE target_id = ?", (old,))
                db.execute(
                    "UPDATE OR IGNORE relations SET entity_id = ?"
                    " WHERE entity_id = ? AND target_id != ?",
                    (new, old, new),
                )
                for name in ("names", "codes", "relations", "entities"):
                    db.execute(f"DELETE FROM {name} WHERE entity_id = ?", (old,))


def change_links(databases: Sequence[Path], rows: Sequence[Mapping[str, str]]) -> None:
    """Add and drop the ``contained_in`` links of *rows*.

    A place that is also a city is in two databases.

    Raises:
        ValueError: If a place or an added parent is in no database, or a link to drop is absent.
    """
    held: dict[Path, set[str]] = {}
    for database in databases:
        with closing(sqlite3.connect(database)) as db:
            held[database] = {
                key for (key,) in db.execute("SELECT entity_id FROM entities")
            }
    named = {row["entity_id"] for row in rows}
    named |= {row["parent"] for row in rows if row["change"] == "add"}
    if unknown := named.difference(*held.values()):
        raise ValueError(f"Links of unknown places: {sorted(unknown)}")
    for database in databases:
        with closing(sqlite3.connect(database)) as db, db:
            for row in rows:
                link = row["entity_id"], row["parent"]
                if row["entity_id"] not in held[database]:
                    continue
                if row["change"] == "add":
                    db.execute(
                        "INSERT INTO relations"
                        " VALUES (?, 'contained_in', ?, NULL, NULL)",
                        link,
                    )
                elif not db.execute(
                    "DELETE FROM relations WHERE entity_id = ?"
                    " AND relation_type = 'contained_in' AND target_id = ?",
                    link,
                ).rowcount:
                    raise ValueError(f"No link to drop: {link}")


def store_countries(databases: Sequence[Path], countries: Path) -> None:
    """Give each place the ``country_code`` of the country that it is in.

    That is the country that the fewest links lead to, and a territory before the
    country around it. Of several, such as Ukraine and Russia for a town in Crimea, it
    is the one in the ISO 3166-2 code of the nearest area that has one. A place without
    such a code, or in a former country, gets none.

    Args:
        databases: The packs of places.
        countries: The pack of countries, which has their ISO codes.
    """
    with closing(sqlite3.connect(countries)) as db:
        iso2 = dict(
            db.execute(
                "SELECT entity_id, value FROM codes JOIN entities USING (entity_id)"
                " WHERE system = 'iso2' AND valid_until IS NULL"
            )
        )
    parents: dict[str, set[str]] = {key: {up} for key, up in _TERRITORIES.items()}
    subdivisions: dict[str, str] = {}
    for database in (*databases, countries):
        with closing(sqlite3.connect(database)) as db:
            for place, parent in db.execute(
                "SELECT entity_id, target_id FROM relations"
                " WHERE relation_type = 'contained_in'"
            ):
                parents.setdefault(place, set()).add(parent)
            subdivisions.update(
                db.execute(
                    "SELECT entity_id, value FROM codes WHERE system = 'iso3166_2'"
                )
            )
    for database in databases:
        with closing(sqlite3.connect(database)) as db, db:
            keys = [key for (key,) in db.execute("SELECT entity_id FROM entities")]
            found = {key: _country(key, parents, iso2, subdivisions) for key in keys}
            db.executemany(
                """UPDATE entities
                   SET attrs_json = json_set(
                       coalesce(attrs_json, '{}'), '$.country_code', ?
                   )
                   WHERE entity_id = ?""",
                [(code, key) for key, code in found.items() if code],
            )
            lacking = sum(code is None for code in found.values())
            print(f"{database.parent.name}: {lacking} places without a country")


def _country(
    place: str,
    parents: Mapping[str, set[str]],
    iso2: Mapping[str, str],
    subdivisions: Mapping[str, str],
) -> str | None:
    """Return the code of the country of *place*."""
    for level in _levels(place, parents):
        if found := level & iso2.keys():
            around = {up for key in found for up in parents.get(key, ())}
            claims = {iso2[key] for key in found - around}
            break
    else:
        return None
    if len(claims) == 1:
        return claims.pop()
    for level in _levels(place, parents):
        codes = {subdivisions[key][:2] for key in level & subdivisions.keys()} & claims
        if len(codes) == 1:
            return codes.pop()
    return None


def _levels(place: str, parents: Mapping[str, set[str]]) -> Iterator[set[str]]:
    """Yield *place*, then what it is in, then what that is in."""
    seen, level = {place}, {place}
    while level:
        yield level
        level = {up for key in level for up in parents.get(key, ())} - seen
        seen |= level
