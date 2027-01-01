"""One record for each organization, from the several that the sources have.

Data Commons, the OECD, the World Bank and UN statistics each list the same
organizations, and some of the same groups and former countries.
``_core/linking/data/retired_ids.json`` says which record stands for each one. This
step copies the names, codes and links of the others to it. Packaging then leaves
out the retired records.

It runs after the OECD enricher, over all the databases of a build together,
because the records of one organization can sit in different domains.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path
from typing import Any, NamedTuple

from pydantic import Field, RootModel

from resolvekit._core.linking.record_links import SHARES_CODE_PREFIX
from resolvekit._core.linking.retired import retired_ids
from resolvekit._core.util.normalization import TextNormalizer
from resolvekit._packs.org.pack import ORG_NORMALIZATION_PROFILE
from resolvekit.builder.module_catalog import UN_STATISTICS_INSTITUTIONS
from resolvekit.builder.oecd_curation import how_to_drop_name, load_curation
from resolvekit.builder.oecd_dac import (
    INSTITUTION_ENTITY_TYPE,
    _normalizer,
)
from resolvekit.builder.pipeline.contribution import GraphContribution, name_row
from resolvekit.builder.shared_names import (
    SHARED_NAMES_YAML,
    load_shared_names,
    may_share_name,
)
from resolvekit.builder.source_files import (
    EntityId,
    ListedName,
    Name,
    Names,
    NamesByLanguage,
    PackNames,
    SourceModel,
    read_source,
    shared_name_problems,
)
from resolvekit.builder.sqlite.context import connect_sqlite

# How a query for each domain is normalized. A name stored in the same form is also
# found with a typing error.
_NAME_KEYS = {
    "geo": _normalizer.normalize,
    "org": TextNormalizer(ORG_NORMALIZATION_PROFILE).normalize,
}
_INSTITUTIONS_YAML = Path(__file__).parent / "data" / "institutions.yaml"
_TRANSLATIONS_YAML = Path(__file__).parent / "data" / "organization_names.yaml"
_RETIRED_IDS_JSON = (
    Path(__file__).parents[1] / "_core" / "linking" / "data" / "retired_ids.json"
)

# Channels and the regions of UN statistics repeat the names of organizations and
# groups, and matching puts them after the records that they repeat.
_REPEATING_TYPES = frozenset({"org.channel", "geo.region"})

# A build starts from the packs, and no file lists names to take from them.
_RESTORE_PACK = "restore the pack from git if your branch added the name"

# "World Food Programme (WFP)"
_ACRONYM_IN_BRACKETS = re.compile(
    r"(?P<name>[^()]+?) \((?P<acronym>[A-Z][\w-]*[A-Z][\w-]*)\)"
)


class Institutions(SourceModel):
    """The sections of ``institutions.yaml``, by entity ID."""

    version: int
    names: dict[EntityId, Names]
    shown: dict[EntityId, Name]
    parts: dict[EntityId, tuple[EntityId, ...]]


class OrganizationNames(SourceModel):
    """``organization_names.yaml``: names by entity ID and language."""

    version: int
    generated_from: dict[str, Any]
    names: dict[EntityId, NamesByLanguage]


class _RetiredRow(SourceModel):
    replacement: EntityId
    codes: dict[str, str] = Field(default_factory=dict)
    module: str | None = None


class _RetiredIds(RootModel[dict[EntityId, _RetiredRow]]):
    """``retired_ids.json``."""


def load_institutions() -> Institutions:
    """Read ``institutions.yaml``. Raises ``SourceFileError`` for a mistake in it."""
    return read_source(_INSTITUTIONS_YAML, Institutions)


def load_organization_names() -> OrganizationNames:
    """Read ``organization_names.yaml``. Raises ``SourceFileError`` for a mistake."""
    return read_source(_TRANSLATIONS_YAML, OrganizationNames)


def check_retired_ids() -> None:
    """Raise ``SourceFileError`` if ``retired_ids.json`` has a wrong or repeated row."""
    read_source(_RETIRED_IDS_JSON, _RetiredIds)


@dataclass
class _Record:
    """One entity as a database holds it, with the IDs of the records linked to it."""

    domain: str
    canonical_name: str
    attrs_json: str
    names: list[dict[str, Any]] = field(default_factory=list)
    codes: dict[str, str] = field(default_factory=dict)
    incoming: list[tuple[str, str, str | None, str | None]] = field(
        default_factory=list
    )


def _read_records(
    databases: Mapping[str, Path], *, named: Iterable[str]
) -> dict[str, _Record]:
    """Read the records that this step merges or moves, and the *named* ones."""
    retired = retired_ids()
    wanted = (
        retired.keys()
        | set(named)
        | {row.replacement for row in retired.values()}
        | set(UN_STATISTICS_INSTITUTIONS)
    )
    records: dict[str, _Record] = {}
    incoming: dict[str, list[tuple[str, str, str | None, str | None]]] = defaultdict(
        list
    )
    for domain, database in databases.items():
        with connect_sqlite(database) as conn:
            present = set()
            for entity_id, name, attrs in conn.execute(
                "SELECT entity_id, canonical_name, attrs_json FROM entities"
            ):
                if entity_id in wanted and entity_id not in records:
                    records[entity_id] = _Record(domain, name, attrs or "{}")
                    present.add(entity_id)
            for entity_id in sorted(present):
                record = records[entity_id]
                keys = ("name_kind", "value", "value_norm", "lang", "script")
                record.names = [
                    dict(zip(keys, row, strict=True))
                    for row in conn.execute(
                        f"SELECT {', '.join(keys)} FROM names WHERE entity_id = ?"
                        " ORDER BY name_kind <> 'canonical', value_norm, lang",
                        (entity_id,),
                    )
                ]
                record.codes = dict(
                    conn.execute(
                        "SELECT system, value FROM codes WHERE entity_id = ?"
                        " ORDER BY system",
                        (entity_id,),
                    )
                )
            for entity_id, relation, target, start, end in conn.execute(
                "SELECT entity_id, relation_type, target_id, valid_from, valid_until"
                " FROM relations ORDER BY entity_id, relation_type"
            ):
                if target in wanted:
                    incoming[target].append((entity_id, relation, start, end))
    for entity_id, record in records.items():
        record.incoming = incoming[entity_id]
    return records


def _with_acronym(name: dict[str, Any]) -> list[dict[str, Any]]:
    """Return a name and, for "World Food Programme (WFP)", its two parts."""
    match = _ACRONYM_IN_BRACKETS.fullmatch(name["value"])
    if match is None:
        return [name]
    return [name, *({**name, "value": match[part]} for part in ("name", "acronym"))]


def _add_names(
    contribution: GraphContribution,
    entity_id: str,
    names: list[dict[str, Any]],
    known: set[str],
    normalize: Callable[[str], str],
) -> None:
    """Add the *names* whose text is not among the *known* ones, as aliases."""
    for name in names:
        # Data Commons built a few names from an ID ("Council_of Europe").
        if "_" in name["value"] or (key := normalize(name["value"])) in known:
            continue
        known.add(key)
        kind = "alias" if name["name_kind"] == "canonical" else name["name_kind"]
        contribution.names.append(
            {**name, "entity_id": entity_id, "name_kind": kind, "value_norm": key}
        )


def _add_code(
    contribution: GraphContribution, entity_id: str, system: str, value: str
) -> None:
    contribution.codes.append(
        {
            "entity_id": entity_id,
            "system": system,
            "value": value,
            "value_norm": value.lower(),
        }
    )


def _move(contribution: GraphContribution, entity_id: str, record: _Record) -> None:
    """Add the institution that a UN statistics record describes."""
    match = _ACRONYM_IN_BRACKETS.fullmatch(record.canonical_name)
    name = match["name"] if match else record.canonical_name
    normalize = _NAME_KEYS["org"]
    norm = normalize(name)
    contribution.entities.append(
        {
            "entity_id": entity_id,
            "entity_type": INSTITUTION_ENTITY_TYPE,
            "canonical_name": name,
            "canonical_name_norm": norm,
            "attrs_json": record.attrs_json,
        }
    )
    contribution.names.append(
        {
            "entity_id": entity_id,
            "name_kind": "canonical",
            "value": name,
            "value_norm": norm,
            "lang": "en",
            "is_preferred": 1,
        }
    )
    record.names = [part for row in record.names for part in _with_acronym(row)]
    _add_names(contribution, entity_id, record.names, {norm}, normalize)
    for system, value in record.codes.items():
        _add_code(contribution, entity_id, system, value)


def build_institution_contributions(
    databases: Mapping[str, Path],
) -> dict[str, GraphContribution]:
    """Compute the rows that give each organization one record (pure read).

    Args:
        databases: The staging database of each domain in the build.

    Returns:
        The rows for each domain. A record whose replacement is in no database
        adds none.
    """
    curation = load_institutions()
    curated, shown, members_of = curation.names, curation.shown, curation.parts
    translations = load_organization_names().names
    records = _read_records(
        databases,
        named={
            *curated,
            *shown,
            *translations,
            *members_of,
            *chain(*members_of.values()),
        },
    )
    contributions = {domain: GraphContribution() for domain in databases}

    if "org" in databases:
        for entity_id in UN_STATISTICS_INSTITUTIONS:
            record = records.get(entity_id)
            if record is not None and record.domain != "org":
                _move(contributions["org"], entity_id, record)
                record.domain = "org"

    names = {
        entity_id: {_NAME_KEYS[record.domain](name["value"]) for name in record.names}
        for entity_id, record in records.items()
    }
    retired = retired_ids()
    for old_id, row in retired.items():
        old, new = records.get(old_id), records.get(row.replacement)
        if old is None or new is None:
            continue
        contribution = contributions[new.domain]
        parts = [part for name in old.names for part in _with_acronym(name)]
        known = names[row.replacement]
        _add_names(contribution, row.replacement, parts, known, _NAME_KEYS[new.domain])
        for system, value in old.codes.items():
            if system not in new.codes:
                new.codes[system] = value
                _add_code(contribution, row.replacement, system, value)

    for entity_id, values in curated.items():
        if (record := records.get(entity_id)) is not None:
            domain = record.domain
            aliases = [
                {"name_kind": "alias", "value": value, "lang": "en"} for value in values
            ]
            _add_names(
                contributions[domain],
                entity_id,
                aliases,
                names[entity_id],
                _NAME_KEYS[domain],
            )

    for entity_id, name in shown.items():
        if (record := records.get(entity_id)) is not None:
            contribution = contributions[record.domain]
            normalize = _NAME_KEYS[record.domain]
            contribution.canonical_names.append(
                name_row(
                    entity_id,
                    name,
                    value_norm=normalize(name),
                    name_kind="canonical",
                    is_preferred=1,
                )
            )
            # Data Commons built a few names from an ID ("Dev Bank_of the ...").
            contribution.names_to_delete.extend(
                {"entity_id": entity_id, "value_norm": row["value_norm"]}
                for row in record.names
                if "_" in row["value"]
            )

    for entity_id, by_language in translations.items():
        if (record := records.get(entity_id)) is not None:
            contributions[record.domain].names.extend(
                {
                    "entity_id": entity_id,
                    "name_kind": "alias",
                    "value": value,
                    "value_norm": _NAME_KEYS[record.domain](value),
                    "lang": lang,
                    "script": "",
                    "is_preferred": int(value == values[0]),
                }
                for lang, values in by_language.items()
                for value in values
            )

    for whole, members in members_of.items():
        for member in members:
            if whole in records and member in records:
                contributions[records[member].domain].relations.append(
                    {
                        "entity_id": member,
                        "relation_type": "subsidiary_of",
                        "target_id": whole,
                    }
                )

    _retarget(contributions, databases, records)
    return contributions


def _retarget(
    contributions: dict[str, GraphContribution],
    databases: Mapping[str, Path],
    records: Mapping[str, _Record],
) -> None:
    """Point the links to a retired record at its replacement."""
    retired = retired_ids()
    ids = {}
    for domain, database in databases.items():
        with connect_sqlite(database) as conn:
            ids[domain] = {
                row[0] for row in conn.execute("SELECT entity_id FROM entities")
            }
    for old_id, row in retired.items():
        if old_id not in records:
            continue
        for source, relation, start, end in records[old_id].incoming:
            if (
                source in retired
                or source == row.replacement
                or relation.startswith(SHARES_CODE_PREFIX)
            ):
                continue
            for domain, present in ids.items():
                if source in present:
                    contributions[domain].relations.append(
                        {
                            "entity_id": source,
                            "relation_type": relation,
                            "target_id": row.replacement,
                            "valid_from": start,
                            "valid_until": end,
                        }
                    )


class _Given(NamedTuple):
    """An entity that a file names, the keys to it, and the name given there."""

    place: str
    entity_id: str
    name: str | None = None


def _given() -> Iterator[_Given]:
    """Yield the entities and names of ``institutions.yaml`` and the translations."""
    curation = load_institutions()
    file = _INSTITUTIONS_YAML.name
    for entity_id, names in curation.names.items():
        for name in names:
            yield _Given(f"{file}: names: {entity_id}", entity_id, name)
    for entity_id, name in curation.shown.items():
        yield _Given(f"{file}: shown: {entity_id}", entity_id, name)
    for whole, members in curation.parts.items():
        for entity_id in (whole, *members):
            yield _Given(f"{file}: parts: {whole}", entity_id)
    for entity_id, by_language in load_organization_names().names.items():
        for lang, names in by_language.items():
            place = f"{_TRANSLATIONS_YAML.name}: names: {entity_id}: {lang}"
            for name in names:
                yield _Given(place, entity_id, name)


def organization_problems(packs: PackNames) -> list[str]:
    """Report the mistakes that the lists of organizations show beside the records.

    Args:
        packs: The records and names that the packs will hold.
    """
    problems: dict[str, None] = {}
    # ``unknown_curated_ids`` reports the unknown IDs of the OECD file.
    listed = [
        name for name in load_curation().added_names() if name.entity_id in packs.types
    ]
    for place, entity_id, name in _given():
        if entity_id in packs.types:
            if name is not None:
                listed.append(ListedName(place, entity_id, name))
        elif entity_id in retired_ids():
            replacement = retired_ids()[entity_id].replacement
            problems[f"{place}: {entity_id} is retired. Write {replacement}"] = None
        else:
            problems[f"{place}: no pack has {entity_id}. Correct the ID"] = None

    def is_rival(entity_id: str, other: str) -> bool:
        kind, other_kind = packs.types[entity_id], packs.types[other]
        return (
            kind != "org.channel"
            and other_kind not in _REPEATING_TYPES
            and kind.partition(".")[0] == other_kind.partition(".")[0]
            and not may_share_name(entity_id, other)
        )

    taken = shared_name_problems(
        listed,
        packs,
        file=SHARED_NAMES_YAML.name,
        shared=load_shared_names().names,
        normalizers=_NAME_KEYS.values(),
        is_rival=is_rival,
        how_to_undo=lambda entity_id: how_to_drop_name(entity_id) or _RESTORE_PACK,
    )
    return [*problems, *taken]


def retired_id_problems(
    shipped: Collection[str], codes: Mapping[str, Mapping[str, str]]
) -> tuple[list[str], list[str]]:
    """Compare ``retired_ids.json`` with the records of a build.

    A record that has joined another is no longer in the packs. If it had a ``dcid``
    code, that code is on the record that replaced it, or in the ``codes`` of its row.

    Args:
        shipped: The IDs that the packs will hold.
        codes: The codes of every record of the build by system, by entity ID. The
            retired records that the packs or source lists still hold are among them.

    Returns:
        The mistakes, and a note for each ID of which the build has no trace.
    """
    retired = retired_ids()
    problems = []
    notes = []
    for entity_id, row in retired.items():
        where = f"{_RETIRED_IDS_JSON.name}: {entity_id}"
        if row.replacement in retired:
            further = retired[row.replacement].replacement
            problems.append(
                f"{where}: the row leads back to itself. Write the ID of the record "
                "that stands for this one"
                if further in (entity_id, row.replacement)
                else f"{where}: the replacement {row.replacement} is itself retired. "
                f"Write {further}"
            )
            continue
        if row.module is not None:
            continue  # `replay_remote` applies the row to the optional packs.
        if row.replacement not in shipped:
            problems.append(
                f"{where}: no pack has the replacement {row.replacement}. Write the ID "
                "of the record that stands for this one"
            )
            continue
        kept = codes.get(row.replacement, {})
        if entity_id not in codes:
            if entity_id not in (kept.get("dcid"), row.codes.get("dcid")):
                notes.append(
                    f"{where}: no pack or source has this ID. The build cannot tell a "
                    "retired record from a wrong ID. check_retention compares the row "
                    "with the last release"
                )
            continue
        for system, value in codes[entity_id].items():
            if value not in (kept.get(system), row.codes.get(system)):
                problems.append(
                    f"{where}: {row.replacement} has another {system} code, so the code "
                    f'{value!r} would be lost. Add "{system}": "{value}" to "codes"'
                )
    return problems, notes
