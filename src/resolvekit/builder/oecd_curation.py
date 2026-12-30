"""Curated facts that the OECD code lists leave out.

Runs after the OECD enricher has written its entities, over all the databases of
a build together. ``data/oecd_curation.yaml`` holds the facts and their sources.
``data/oecd_channels.yaml`` has the provider code of the channels that are donors.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from resolvekit._core.linking.record_links import (
    SUCCEEDED_BY,
    shares_code_relation,
)
from resolvekit.builder.oecd_dac import (
    _OECD_CROSSWALK_YAML,
    INSTITUTION_ENTITY_TYPE,
    _normalizer,
    _resolve_multilateral_donor_entity,
    load_workbook_channels,
)
from resolvekit.builder.pipeline.contribution import GraphContribution, name_row
from resolvekit.builder.source_files import (
    EntityId,
    IsoDate,
    ListedName,
    Name,
    Names,
    SourceModel,
    read_source,
    read_yaml,
)
from resolvekit.builder.sqlite.context import connect_sqlite

_CURATION_YAML = Path(__file__).parent / "data" / "oecd_curation.yaml"

_PROVIDER = "oecd:provider"
_AGENCY = "org/oecd:agency:"
_RECIPIENT = "geo.region/oecd:"
_CHANNEL = "org/oecd:channel:"


class _AgencyName(SourceModel):
    value: Name
    kind: Literal["alias", "acronym"]


class _AgencyFacts(SourceModel):
    """What the OECD list does not record of an agency. The file describes the fields."""

    name: Name | None = None
    names: tuple[_AgencyName, ...] = ()
    former_names: tuple[_AgencyName, ...] = ()
    drop_names: tuple[Name, ...] = ()
    institution: bool = False
    valid_from: IsoDate | None = None
    valid_until: IsoDate | None = None
    succeeded_by: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.succeeded_by and not self.valid_until:
            raise ValueError("succeeded_by needs valid_until")
        return self


class _Aliases(SourceModel):
    aliases: Names


class OecdCuration(SourceModel):
    """The sections of ``oecd_curation.yaml``, by OECD code."""

    version: int
    agencies: dict[str, _AgencyFacts] = Field(default_factory=dict)
    recipients: dict[str, _Aliases] = Field(default_factory=dict)
    recipient_continents: dict[str, EntityId] = Field(default_factory=dict)
    channels: dict[str, _Aliases] = Field(default_factory=dict)

    def entity_ids(self) -> Iterator[tuple[str, str]]:
        """Yield the section and code of each entry, and each entity that it names."""
        for code, facts in self.agencies.items():
            yield f"agencies: {code}", f"{_AGENCY}{code}"
            if facts.succeeded_by:
                yield f"agencies: {code}", f"{_AGENCY}{facts.succeeded_by}"
        for code in self.recipients:
            yield f"recipients: {code}", f"{_RECIPIENT}{code}"
        for code, entity_id in self.recipient_continents.items():
            yield f"recipient_continents: {code}", entity_id
        for code in self.channels:
            yield f"channels: {code}", f"{_CHANNEL}{code}"

    def added_names(self) -> Iterator[ListedName]:
        """Yield each name that the file adds."""
        file = _CURATION_YAML.name
        for code, facts in self.agencies.items():
            place = f"{file}: agencies: {code}"
            entity_id = f"{_AGENCY}{code}"
            if facts.name:
                yield ListedName(f"{place}: name", entity_id, facts.name)
            for field, names in (
                ("names", facts.names),
                ("former_names", facts.former_names),
            ):
                for name in names:
                    yield ListedName(f"{place}: {field}", entity_id, name.value)
        for section, by_code, prefix in (
            ("recipients", self.recipients, _RECIPIENT),
            ("channels", self.channels, _CHANNEL),
        ):
            for code, added in by_code.items():
                place = f"{file}: {section}: {code}: aliases"
                for value in added.aliases:
                    yield ListedName(place, f"{prefix}{code}", value)


def load_curation() -> OecdCuration:
    """Read ``oecd_curation.yaml``.

    Raises:
        SourceFileError: If the file breaks a rule. It holds every problem found.
    """
    return read_source(_CURATION_YAML, OecdCuration)


def how_to_drop_name(entity_id: str) -> str | None:
    """Say where to list a wrong name of an OECD agency. No other record has a place."""
    if not entity_id.startswith(_AGENCY):
        return None
    code = entity_id.removeprefix(_AGENCY)
    return f"list it under agencies: {code}: drop_names in {_CURATION_YAML.name}"


def unknown_curated_ids(known: Collection[str]) -> list[str]:
    """Report the entries of the file whose entity is not among the *known* ones."""
    return [
        f"{_CURATION_YAML.name}: {place}: no record has the ID {entity_id}. Correct the "
        "code, or delete the entry"
        for place, entity_id in load_curation().entity_ids()
        if entity_id not in known
    ]


def _read_entity_ids(databases: Iterable[Path]) -> set[str]:
    entity_ids: set[str] = set()
    for database in databases:
        with connect_sqlite(database) as conn:
            entity_ids.update(
                row[0] for row in conn.execute("SELECT entity_id FROM entities")
            )
    return entity_ids


def _share_code(
    contribution: GraphContribution,
    *,
    entity_id: str,
    system: str,
    value: str,
    owner: str,
) -> None:
    """Give *entity_id* a code that belongs to *owner*."""
    contribution.codes.append(
        {
            "entity_id": entity_id,
            "system": system,
            "value": value,
            "value_norm": value.lower(),
        }
    )
    contribution.relations.append(
        {
            "entity_id": entity_id,
            "relation_type": shares_code_relation(system),
            "target_id": owner,
        }
    )


def _alias(entity_id: str, value: str, *, kind: str = "alias") -> dict[str, Any]:
    return {
        "entity_id": entity_id,
        "name_kind": kind,
        "value": value,
        "value_norm": _normalizer.normalize(value),
        "lang": "en",
    }


def _link_channels(contribution: GraphContribution, entity_ids: set[str]) -> None:
    """Give each channel that is also a donor the code of its provider.

    The code points to the donor record.
    """
    code_owners = read_yaml(_OECD_CROSSWALK_YAML).get("providers") or {}
    for row in load_workbook_channels():
        entity_id = f"{_CHANNEL}{row['code']}"
        code = row.get("provider")
        if code is None or entity_id not in entity_ids:
            continue
        _share_code(
            contribution,
            entity_id=entity_id,
            system=_PROVIDER,
            value=code,
            owner=code_owners.get(code) or f"org/oecd:provider:{code}",
        )


def _add_curated_facts(contribution: GraphContribution, entity_ids: set[str]) -> None:
    curation = load_curation()
    code_owners = read_yaml(_OECD_CROSSWALK_YAML).get("providers") or {}

    for code, entity_id in curation.recipient_continents.items():
        if entity_id in entity_ids:
            _share_code(
                contribution,
                entity_id=entity_id,
                system="oecd:recipient",
                value=code,
                owner=f"{_RECIPIENT}{code}",
            )

    for code, facts in curation.agencies.items():
        entity_id = f"{_AGENCY}{code}"
        if entity_id not in entity_ids:
            continue
        contribution.names.extend(
            _alias(entity_id, name.value, kind=name.kind)
            for name in (*facts.names, *facts.former_names)
        )
        contribution.respelled_names.extend(
            _alias(entity_id, name.value)
            for name in facts.names
            if name.kind == "alias"
        )
        if facts.name:
            contribution.canonical_names.append(
                name_row(
                    entity_id,
                    facts.name,
                    value_norm=_normalizer.normalize(facts.name),
                    name_kind="canonical",
                    is_preferred=1,
                )
            )
        contribution.names_to_delete.extend(
            {"entity_id": entity_id, "value_norm": _normalizer.normalize(value)}
            for value in facts.drop_names
        )
        if facts.institution:
            contribution.entity_types.append(
                {"entity_id": entity_id, "entity_type": INSTITUTION_ENTITY_TYPE}
            )
            donor = code.split(":", 1)[0]
            contribution.relations_to_delete.append(
                {
                    "entity_id": entity_id,
                    "relation_type": "subsidiary_of",
                    "target_id": _resolve_multilateral_donor_entity(donor, code_owners),
                }
            )
        if facts.valid_from or facts.valid_until:
            contribution.entity_validity_updates.append(
                {
                    "entity_id": entity_id,
                    "valid_from": facts.valid_from,
                    "valid_until": facts.valid_until,
                }
            )
        if facts.succeeded_by:
            contribution.relations.append(
                {
                    "entity_id": entity_id,
                    "relation_type": SUCCEEDED_BY,
                    "target_id": f"{_AGENCY}{facts.succeeded_by}",
                    "valid_from": facts.valid_until,
                }
            )

    for by_code, prefix in (
        (curation.recipients, _RECIPIENT),
        (curation.channels, _CHANNEL),
    ):
        for code, added in by_code.items():
            entity_id = f"{prefix}{code}"
            if entity_id in entity_ids:
                contribution.names.extend(
                    _alias(entity_id, value) for value in added.aliases
                )


def build_oecd_curation_contribution(databases: Sequence[Path]) -> GraphContribution:
    """Compute the curated rows for all *databases* together (pure read).

    Use ``rows_for`` to take the part that belongs in one database.
    """
    entity_ids = _read_entity_ids(databases)
    contribution = GraphContribution()
    _add_curated_facts(contribution, entity_ids)
    _link_channels(contribution, entity_ids)
    return contribution


def rows_for(contribution: GraphContribution, database: Path) -> GraphContribution:
    """Return the rows of *contribution* whose entity is in *database*."""
    with connect_sqlite(database) as conn:
        present = {row[0] for row in conn.execute("SELECT entity_id FROM entities")}

    def keep(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [row for row in rows if row["entity_id"] in present]

    return GraphContribution(
        names=keep(contribution.names),
        canonical_names=keep(contribution.canonical_names),
        codes=keep(contribution.codes),
        relations=keep(contribution.relations),
        entity_validity_updates=keep(contribution.entity_validity_updates),
        names_to_delete=keep(contribution.names_to_delete),
        relations_to_delete=keep(contribution.relations_to_delete),
        entity_types=keep(contribution.entity_types),
        respelled_names=keep(contribution.respelled_names),
    )
