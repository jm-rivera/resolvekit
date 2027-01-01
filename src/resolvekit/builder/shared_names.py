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
from typing import Annotated, Any

from pydantic import AfterValidator

from resolvekit._packs.org._donor import agency_donor
from resolvekit.builder.source_files import (
    Name,
    Sharers,
    SourceModel,
    name_key,
    read_source,
)

SHARED_NAMES_YAML = Path(__file__).parent / "data" / "shared_names.yaml"


def _check_names_once(names: dict[str, Any]) -> dict[str, Any]:
    first: dict[str, str] = {}
    for name in names:
        other = first.setdefault(name_key(name), name)
        if other != name:
            raise ValueError(f"{name!r} is the same name as {other!r}. Keep one")
    return names


def _check_codes_once(codes: dict[str, Any]) -> dict[str, Any]:
    first: dict[str, str] = {}
    for code in codes:
        other = first.setdefault(code.casefold(), code)
        if other != code:
            raise ValueError(f"{code!r} is the same code as {other!r}. Keep one")
    return codes


class SharedNames(SourceModel):
    """``shared_names.yaml``: entity IDs by name, and by code system and code."""

    names: Annotated[dict[Name, Sharers], AfterValidator(_check_names_once)]
    codes: dict[str, Annotated[dict[str, Sharers], AfterValidator(_check_codes_once)]]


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
    written: dict[str, str] = {}  # A name of each key.
    for database in databases:
        # Any other mode can write to the file, whose checksum is in the manifest.
        uri = database.resolve().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            labels.update(db.execute("SELECT entity_id, canonical_name FROM entities"))
            for entity_id, name in db.execute("SELECT entity_id, value FROM names"):
                names[name_key(name)].add(entity_id)
                written.setdefault(name_key(name), name)
            for entity_id, system, code in db.execute(
                "SELECT entity_id, system, value_norm FROM codes"
            ):
                codes[f"{system}: {code}"].add(entity_id)
    listed = load_shared_names()
    return [
        *_problems(
            "names",
            names,
            {name_key(name): (name, ids) for name, ids in listed.names.items()},
            labels,
            written,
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
            {},
        ),
    ]


def _problems(
    section: str,
    stored: Mapping[str, Collection[str]],
    listed: Mapping[str, tuple[str, Collection[str]]],
    labels: Mapping[str, str],
    spelling: Mapping[str, str],
) -> Iterator[str]:
    """Yield what is shared and not listed, and what is listed and not shared."""
    file = SHARED_NAMES_YAML.name
    for key, holders in sorted(stored.items()):
        _, allowed = listed.get(key, ("", ()))
        clash = {
            entity_id
            for pair in combinations(sorted(holders), 2)
            if not (may_share_name(*pair) or set(pair) <= set(allowed))
            for entity_id in pair
        }
        if clash:
            yield (
                f"{spelling.get(key, key)!r} belongs to {_described(clash, labels)}. "
                f"Take it from the wrong record, or list it under {section} in {file}"
            )
    for key, (written, ids) in listed.items():
        for entity_id in ids:
            if entity_id not in stored.get(key, ()):
                yield (
                    f"{file}: {section}: {written}: {entity_id} does not have it. "
                    "Correct the ID, or delete it here"
                )


def may_share_name(one: str, other: str) -> bool:
    """Tell whether two records are agencies of different donors."""
    donors = agency_donor(one), agency_donor(other)
    return None not in donors and donors[0] != donors[1]


def _described(entity_ids: Iterable[str], labels: Mapping[str, str]) -> str:
    return " and ".join(f"{one} ({labels[one]})" for one in sorted(entity_ids))
