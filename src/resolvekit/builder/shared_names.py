"""The names and codes that several records have, and a check of the finished packs.

``data/shared_names.yaml`` lists them. A name or code that two other records share is a
mistake, whichever step of the build wrote it.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping
from contextlib import closing
from itertools import combinations
from pathlib import Path

from resolvekit._core.util.normalization import TextNormalizer, fold_for_match
from resolvekit._packs.org._donor import agency_donor
from resolvekit.builder.source_files import (
    Name,
    Sharers,
    SourceModel,
    read_source,
)

SHARED_NAMES_YAML = Path(__file__).parent / "data" / "shared_names.yaml"

_normalize = TextNormalizer().normalize


class SharedNames(SourceModel):
    """``shared_names.yaml``: entity IDs by name, and by code system and code."""

    names: dict[Name, Sharers]
    codes: dict[str, dict[str, Sharers]]


def load_shared_names() -> SharedNames:
    """Read ``shared_names.yaml``. Raises ``SourceFileError`` for a mistake in it."""
    return read_source(SHARED_NAMES_YAML, SharedNames)


def shared_in_packs_problems(databases: Collection[Path]) -> list[str]:
    """Report the names and codes that several records of *databases* share.

    Agencies of different donors can have one name, such as "Ministry of Finance".

    Args:
        databases: The packs that a resolver opens together.

    Raises:
        SourceFileError: If ``shared_names.yaml`` breaks a rule.
    """
    labels: dict[str, str] = {}
    names: defaultdict[str, set[str]] = defaultdict(set)
    codes: defaultdict[str, set[str]] = defaultdict(set)
    for database in databases:
        # Any other mode can write to the file, whose checksum is in the manifest.
        uri = database.resolve().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            labels.update(db.execute("SELECT entity_id, canonical_name FROM entities"))
            for entity_id, name in db.execute(
                "SELECT entity_id, value_norm FROM names"
            ):
                names[fold_for_match(name)].add(entity_id)
            for entity_id, system, code in db.execute(
                "SELECT entity_id, system, value_norm FROM codes"
            ):
                codes[f"{system}: {code}"].add(entity_id)
    listed = load_shared_names()
    return [
        *_problems(
            "names",
            names,
            {
                fold_for_match(_normalize(name)): (name, ids)
                for name, ids in listed.names.items()
            },
            labels,
        ),
        *_problems(
            "codes",
            codes,
            {
                f"{system}: {code.casefold()}": (f"{system}: {code}", ids)
                for system, by_code in listed.codes.items()
                for code, ids in by_code.items()
            },
            labels,
        ),
    ]


def _problems(
    section: str,
    stored: Mapping[str, Collection[str]],
    listed: Mapping[str, tuple[str, Collection[str]]],
    labels: Mapping[str, str],
) -> Iterator[str]:
    """Yield what is shared and not listed, and what is listed and not shared."""
    file = SHARED_NAMES_YAML.name
    for key, holders in sorted(stored.items()):
        _, allowed = listed.get(key, ("", ()))
        clash = {
            entity_id
            for pair in combinations(sorted(holders), 2)
            if not (_may_share(*pair) or set(pair) <= set(allowed))
            for entity_id in pair
        }
        if clash:
            yield (
                f"{key!r} belongs to {_described(clash, labels)}. Take it from the wrong "
                f"record, or list it under {section} in {file}"
            )
    for key, (written, ids) in listed.items():
        for entity_id in ids:
            if entity_id not in stored.get(key, ()):
                yield (
                    f"{file}: {section}: {written}: {entity_id} does not have it. "
                    "Correct the ID, or delete it here"
                )


def _may_share(one: str, other: str) -> bool:
    donors = agency_donor(one), agency_donor(other)
    return None not in donors and donors[0] != donors[1]


def _described(entity_ids: Iterable[str], labels: Mapping[str, str]) -> str:
    return " and ".join(f"{one} ({labels[one]})" for one in sorted(entity_ids))
