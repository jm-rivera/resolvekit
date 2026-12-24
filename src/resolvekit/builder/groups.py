"""Groups enricher: inject curated group entities, aliases, and member_of relations.

Entities and aliases come from ``builder/data/groups.yaml``, and members from the
published lists in ``builder/data/groups/``. Writes into the geo staging SQLite DB.
Idempotent on PKs: re-running produces zero net changes.

Registered as an enricher under COUNTRY_ENTITY_TYPE in pipeline/enrich.py
(countries are always present in geo DBs; group entities are created here).
"""

from __future__ import annotations

import importlib
import logging
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

from resolvekit.builder.pipeline.contribution import (
    GraphContribution,
    RelationReplacementScope,
)
from resolvekit.builder.sqlite.context import connect_sqlite
from resolvekit.core.util.normalization import TextNormalizer

if TYPE_CHECKING:
    from resolvekit.builder.group_snapshots import MemberSnapshot

_yaml: ModuleType | None
try:
    _yaml = importlib.import_module("yaml")
except ImportError:  # pragma: no cover - optional dep
    _yaml = None

logger = logging.getLogger(__name__)

GEO_ORGANIZATION_ENTITY_TYPE = "geo.organization"
_GROUPS_YAML_PATH = Path(__file__).parent / "data" / "groups.yaml"
_SNAPSHOTS_DIR = Path(__file__).parent / "data" / "groups"


def _load_yaml(path: Path) -> dict[str, Any]:
    if _yaml is None:
        raise ImportError(
            "groups enricher requires pyyaml. "
            "Install with: pip install 'resolvekit[data]'"
        )
    with path.open("r", encoding="utf-8") as fh:
        return _yaml.safe_load(fh)


def _load_members(directory: Path) -> dict[str, tuple[MemberSnapshot, ...]]:
    """Read the members of every published group, by group ID."""
    # Importing the enrichers must not need pyyaml, which is an optional dependency.
    from resolvekit.builder.group_snapshots import load_lists

    return {
        group.id: group.members
        for snapshot in load_lists(directory)
        for group in snapshot.groups
    }


def build_group_contribution(db_path: Path) -> GraphContribution:
    """Compute group entities, aliases, and member_of relations (pure read).

    Returns a ``GraphContribution`` with all rows to insert. The caller
    (pipeline) writes them via ``apply_contribution``. Idempotent on re-run.
    """
    data = _load_yaml(_GROUPS_YAML_PATH)
    groups = data.get("groups", [])
    if not groups:
        return GraphContribution()

    members = _load_members(_SNAPSHOTS_DIR)
    normalizer = TextNormalizer()

    # Read the iso3 map in a separate read connection before building rows.
    # Safe because groups only reads iso3 codes that pre-exist (never codes it
    # contributes), and enrichers run after reconcile so codes are already committed.
    with connect_sqlite(db_path) as conn:
        iso3_map: dict[str, str] = {
            str(row[1]).upper(): str(row[0])
            for row in conn.execute(
                "SELECT entity_id, value FROM codes WHERE system = 'iso3'"
            ).fetchall()
        }

    contribution = GraphContribution()
    for group in groups:
        group_contribution = _collect_group(
            group, members.get(group["id"]), normalizer, iso3_map
        )
        contribution.entities.extend(group_contribution.entities)
        contribution.names.extend(group_contribution.names)
        contribution.relations.extend(group_contribution.relations)
        contribution.relation_scopes_to_replace.extend(
            group_contribution.relation_scopes_to_replace
        )
    return contribution


def _collect_group(
    group: dict[str, Any],
    members: tuple[MemberSnapshot, ...] | None,
    normalizer: TextNormalizer,
    iso3_map: dict[str, str],
) -> GraphContribution:
    """Build one group's entity, alias, and relation rows as a contribution.

    ``members`` is None for a group that no list publishes, whose existing
    memberships stay as they are.
    """
    if "members" in group:
        raise ValueError(
            f"groups.yaml: {group['id']} has members, which belong in builder/data/groups/"
        )
    contribution = GraphContribution()
    entity_id: str = group["id"]
    entity_type: str = group.get("type", GEO_ORGANIZATION_ENTITY_TYPE)
    canonical_name: str = group["canonical_name"]
    canonical_name_norm = normalizer.normalize(canonical_name)
    valid_from: str | None = group.get("valid_from")
    valid_until: str | None = group.get("valid_until")

    # snapshot flag goes into attrs_json so it's visible to the resolver's
    # _is_snapshot_entity check.
    snapshot = bool(group.get("snapshot", False))
    attrs_json = '{"snapshot": true}' if snapshot else "{}"

    # If the entity already existed (DC-sourced, e.g. EuropeanUnion or GroupOf7) and
    # the YAML says snapshot=true, we'd want to UPDATE attrs_json. None of
    # the v1 snapshot entities reuse a DC entity_id (snapshots all use the
    # groups/* prefix), so this UPDATE path is omitted in v1. Add when needed.

    contribution.entities.append(
        {
            "entity_id": entity_id,
            "entity_type": entity_type,
            "canonical_name": canonical_name,
            "canonical_name_norm": canonical_name_norm,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "attrs_json": attrs_json,
        }
    )

    for alias in group.get("aliases", []):
        alias_norm = normalizer.normalize(str(alias))
        contribution.names.append(
            {
                "entity_id": entity_id,
                "name_kind": "alias",
                "value": str(alias),
                "value_norm": alias_norm,
                "lang": "en",
                "script": "",
                "is_preferred": 0,
            }
        )

    if members is not None:
        contribution.relation_scopes_to_replace.append(
            RelationReplacementScope(
                target_id=entity_id,
                relation_type="member_of",
            )
        )
        today = date.today()
        # Members that are not countries are only in the catalogue.
        for iso3, member in sorted(_one_period_each(members, today).items()):
            if snapshot and _has_ended(member, today):
                continue
            member_entity_id = iso3_map.get(iso3)
            if member_entity_id is None:
                logger.warning(
                    "groups enricher: unknown iso3 %r for group %r — skipping",
                    iso3,
                    entity_id,
                )
                continue
            contribution.relations.append(
                {
                    "entity_id": member_entity_id,
                    "relation_type": "member_of",
                    "target_id": entity_id,
                    # A snapshot holds today's members, without dates.
                    "valid_from": None if snapshot else _iso(member.valid_from),
                    "valid_until": None if snapshot else _iso(member.valid_until),
                }
            )

    return contribution


def _one_period_each(
    members: tuple[MemberSnapshot, ...], today: date
) -> dict[str, MemberSnapshot]:
    """Return one period per country: the one that holds today, or else the last.

    A pack has room for one period per country and group.
    """
    chosen: dict[str, MemberSnapshot] = {}
    for member in sorted(members, key=lambda m: m.valid_from or date.min):
        if member.iso3 is None:
            continue
        earlier = chosen.get(member.iso3)
        if earlier is None or _has_ended(earlier, today):
            chosen[member.iso3] = member
    return chosen


def _has_ended(member: MemberSnapshot, today: date) -> bool:
    return member.valid_until is not None and member.valid_until <= today


def _iso(day: date | None) -> str | None:
    return day.isoformat() if day else None
