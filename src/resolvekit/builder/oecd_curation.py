"""Curated facts that the OECD code lists leave out.

Runs after the OECD enricher has written its entities, over all the databases of
a build together. ``data/oecd_curation.yaml`` holds the facts and their sources.
``data/oecd_channels.yaml`` has the provider code of the channels that are donors.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from resolvekit._core.linking.record_links import (
    SUCCEEDED_BY,
    shares_code_relation,
)
from resolvekit.builder.oecd_dac import (
    _OECD_CROSSWALK_YAML,
    INSTITUTION_ENTITY_TYPE,
    _load_yaml,
    _normalizer,
    _resolve_multilateral_donor_entity,
    load_workbook_channels,
)
from resolvekit.builder.pipeline.contribution import GraphContribution, name_row
from resolvekit.builder.sqlite.context import connect_sqlite

_CURATION_YAML = Path(__file__).parent / "data" / "oecd_curation.yaml"

_PROVIDER = "oecd:provider"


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
    code_owners = _load_yaml(_OECD_CROSSWALK_YAML).get("providers") or {}
    for row in load_workbook_channels():
        entity_id = f"org/oecd:channel:{row['code']}"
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
    curation = _load_yaml(_CURATION_YAML)
    code_owners = _load_yaml(_OECD_CROSSWALK_YAML).get("providers") or {}

    for code, entity_id in (curation.get("recipient_continents") or {}).items():
        if entity_id in entity_ids:
            _share_code(
                contribution,
                entity_id=entity_id,
                system="oecd:recipient",
                value=code,
                owner=f"geo.region/oecd:{code}",
            )

    for code, facts in (curation.get("agencies") or {}).items():
        entity_id = f"org/oecd:agency:{code}"
        if entity_id not in entity_ids:
            continue
        contribution.names.extend(
            _alias(entity_id, name["value"], kind=name["kind"])
            for section in ("names", "former_names")
            for name in facts.get(section, ())
        )
        contribution.respelled_names.extend(
            _alias(entity_id, name["value"])
            for name in facts.get("names", ())
            if name["kind"] == "alias"
        )
        if name := facts.get("name"):
            contribution.canonical_names.append(
                name_row(
                    entity_id,
                    name,
                    value_norm=_normalizer.normalize(name),
                    name_kind="canonical",
                    is_preferred=1,
                )
            )
        contribution.names_to_delete.extend(
            {"entity_id": entity_id, "value_norm": _normalizer.normalize(value)}
            for value in facts.get("drop_names", ())
        )
        if facts.get("institution"):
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
        if "valid_from" in facts or "valid_until" in facts:
            contribution.entity_validity_updates.append(
                {
                    "entity_id": entity_id,
                    "valid_from": facts.get("valid_from"),
                    "valid_until": facts.get("valid_until"),
                }
            )
        if successor := facts.get("succeeded_by"):
            contribution.relations.append(
                {
                    "entity_id": entity_id,
                    "relation_type": SUCCEEDED_BY,
                    "target_id": f"org/oecd:agency:{successor}",
                    "valid_from": facts["valid_until"],
                }
            )

    for section, prefix in (
        ("recipients", "geo.region/oecd:"),
        ("channels", "org/oecd:channel:"),
    ):
        for code, facts in (curation.get(section) or {}).items():
            entity_id = f"{prefix}{code}"
            if entity_id in entity_ids:
                contribution.names.extend(
                    _alias(entity_id, value) for value in facts["aliases"]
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
