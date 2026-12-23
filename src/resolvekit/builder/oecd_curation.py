"""Curated OECD facts and the merging of duplicate organization records.

Runs after the OECD enricher has written its entities, over all the databases of
a build together, because a provider record and the record it duplicates can sit
in different domains. ``data/oecd_curation.yaml`` holds the facts and their
sources. ``packs/org/data/same_as.json`` holds the reviewed duplicates.
``data/oecd_channels.yaml`` has the provider code of the channels that are donors.

Two records of one institution exist when Data Commons and the OECD both list it.
Resolution returns the record that stands for both, so that record also needs the
other one's names, DCID and provider code.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from resolvekit.builder.oecd_dac import (
    _OECD_CROSSWALK_YAML,
    _load_yaml,
    _normalizer,
    load_workbook_channels,
)
from resolvekit.builder.pipeline.contribution import GraphContribution
from resolvekit.builder.sqlite.context import connect_sqlite
from resolvekit.core.linking.record_links import (
    SHARES_CODE_PREFIX,
    SUCCEEDED_BY,
    shares_code_relation,
)
from resolvekit.core.util.normalization import TextNormalizer
from resolvekit.packs.org.constraints.same_as import org_same_as
from resolvekit.packs.org.pack import ORG_NORMALIZATION_PROFILE

_CURATION_YAML = Path(__file__).parent / "data" / "oecd_curation.yaml"

_PROVIDER = "oecd:provider"
_PROVIDER_TYPE = "org.development_finance_provider"
_SHARED_SYSTEMS = ("dcid", _PROVIDER)


@dataclasses.dataclass
class _Records:
    """The entities, names and codes of every database in the build."""

    types: dict[str, str] = dataclasses.field(default_factory=dict)
    names: dict[str, list[dict[str, Any]]] = dataclasses.field(default_factory=dict)
    # entity ID -> system -> (value, ID of the record the code belongs to)
    codes: dict[str, dict[str, tuple[str, str]]] = dataclasses.field(
        default_factory=dict
    )


def _read_records(databases: Iterable[Path]) -> _Records:
    records = _Records()
    for database in databases:
        with connect_sqlite(database) as conn:
            records.types.update(
                conn.execute("SELECT entity_id, entity_type FROM entities")
            )
            for entity_id, *name in conn.execute(
                "SELECT entity_id, value, value_norm, lang, script FROM names"
                " WHERE entity_id IN (SELECT entity_id FROM entities"
                " WHERE entity_type = ?)"
                " ORDER BY entity_id, name_kind, value_norm, lang",
                (_PROVIDER_TYPE,),
            ):
                keys = ("value", "value_norm", "lang", "script")
                records.names.setdefault(entity_id, []).append(
                    dict(zip(keys, name, strict=True))
                )
            owners = {
                (entity_id, relation_type.removeprefix(SHARES_CODE_PREFIX)): target
                for entity_id, relation_type, target in conn.execute(
                    "SELECT entity_id, relation_type, target_id FROM relations"
                    " WHERE relation_type LIKE ?",
                    (f"{SHARES_CODE_PREFIX}%",),
                )
            }
            for entity_id, system, value in conn.execute(
                "SELECT entity_id, system, value FROM codes WHERE system IN (?, ?)",
                _SHARED_SYSTEMS,
            ):
                records.codes.setdefault(entity_id, {})[system] = (
                    value,
                    owners.get((entity_id, system), entity_id),
                )
    return records


def _share_code(
    contribution: GraphContribution,
    records: _Records,
    *,
    entity_id: str,
    system: str,
    value: str,
    owner: str,
) -> None:
    """Give *entity_id* a code that belongs to *owner*."""
    records.codes.setdefault(entity_id, {})[system] = (value, owner)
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


def _link_channels(contribution: GraphContribution, records: _Records) -> None:
    """Give each channel that is also a donor the code of its provider.

    The code points to the organization that a lookup within the org domain
    returns. Some codes belong to a UN statistics record, so the channel points
    there too, for a resolver that loads no other organizations.
    """
    statistics_records = _load_yaml(_OECD_CROSSWALK_YAML).get("providers") or {}
    organizations = _load_yaml(_CURATION_YAML).get("provider_codes") or {}
    for row in load_workbook_channels():
        entity_id = f"org/oecd:channel:{row['code']}"
        code = row.get("provider")
        if code is None or entity_id not in records.types:
            continue
        _share_code(
            contribution,
            records,
            entity_id=entity_id,
            system=_PROVIDER,
            value=code,
            owner=organizations.get(code) or f"org/oecd:provider:{code}",
        )
        if record := statistics_records.get(code):
            contribution.relations.append(
                {
                    "entity_id": entity_id,
                    "relation_type": shares_code_relation(_PROVIDER),
                    "target_id": record,
                }
            )


def _add_curated_facts(contribution: GraphContribution, records: _Records) -> None:
    curation = _load_yaml(_CURATION_YAML)
    crosswalk = _load_yaml(_OECD_CROSSWALK_YAML)
    providers = crosswalk.get("providers") or {}

    for code, entity_id in (curation.get("provider_codes") or {}).items():
        if entity_id not in records.types or _PROVIDER in records.codes.get(
            entity_id, {}
        ):
            continue
        _share_code(
            contribution,
            records,
            entity_id=entity_id,
            system=_PROVIDER,
            value=code,
            owner=providers.get(code) or f"org/oecd:provider:{code}",
        )

    for code, entity_id in (curation.get("recipient_continents") or {}).items():
        if entity_id in records.types:
            _share_code(
                contribution,
                records,
                entity_id=entity_id,
                system="oecd:recipient",
                value=code,
                owner=f"geo.region/oecd:{code}",
            )

    for code, facts in (curation.get("agencies") or {}).items():
        entity_id = f"org/oecd:agency:{code}"
        if entity_id not in records.types:
            continue
        contribution.names.extend(
            _alias(entity_id, name["value"], kind=name["kind"])
            for section in ("names", "former_names")
            for name in facts.get(section, ())
        )
        if successor := facts.get("succeeded_by"):
            contribution.entity_validity_updates.append(
                {"entity_id": entity_id, "valid_until": facts["valid_until"]}
            )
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
            if entity_id in records.types:
                contribution.names.extend(
                    _alias(entity_id, value) for value in facts["aliases"]
                )


def _merge_duplicates(contribution: GraphContribution, records: _Records) -> None:
    """Copy names and codes from each duplicate to the records that stand for it."""
    same_as = org_same_as()
    normalize = TextNormalizer(ORG_NORMALIZATION_PROFILE).normalize

    # A kept record holds one DCID. The provider's comes before the lender's.
    duplicates = sorted(
        (d for d in same_as if d in records.types),
        key=lambda d: (records.types[d] != _PROVIDER_TYPE, d),
    )
    for duplicate in duplicates:
        for kept in same_as[duplicate]:
            if kept not in records.types:
                continue
            for system, (value, owner) in records.codes.get(duplicate, {}).items():
                if system not in records.codes.get(kept, {}):
                    _share_code(
                        contribution,
                        records,
                        entity_id=kept,
                        system=system,
                        value=value,
                        owner=owner,
                    )

        # AIIB and EBRD have two such records, an agency that holds the acronym
        # and a provider that holds the full name. A copy would make both tie.
        kept, *others = same_as[duplicate]
        if others or records.types.get(kept) != _PROVIDER_TYPE:
            continue
        known = {normalize(name["value"]) for name in records.names.get(kept, ())}
        for name in records.names.get(duplicate, ()):
            if (key := normalize(name["value"])) not in known:
                known.add(key)
                contribution.names.append(
                    {**name, "entity_id": kept, "name_kind": "alias"}
                )


def build_oecd_curation_contribution(databases: Sequence[Path]) -> GraphContribution:
    """Compute the curated rows for all *databases* together (pure read).

    Use ``rows_for`` to take the part that belongs in one database.
    """
    records = _read_records(databases)
    contribution = GraphContribution()
    _add_curated_facts(contribution, records)
    _link_channels(contribution, records)
    _merge_duplicates(contribution, records)
    return contribution


def rows_for(contribution: GraphContribution, database: Path) -> GraphContribution:
    """Return the rows of *contribution* whose entity is in *database*."""
    with connect_sqlite(database) as conn:
        present = {row[0] for row in conn.execute("SELECT entity_id FROM entities")}

    def keep(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [row for row in rows if row["entity_id"] in present]

    return GraphContribution(
        names=keep(contribution.names),
        codes=keep(contribution.codes),
        relations=keep(contribution.relations),
        entity_validity_updates=keep(contribution.entity_validity_updates),
    )
