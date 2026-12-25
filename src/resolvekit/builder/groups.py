"""Groups enricher: inject curated group entities and aliases, without members.

Entities and aliases come from ``builder/data/groups.yaml``. The members of a
published group are only in the group catalogue, so the links from countries to
such groups that Data Commons supplies are removed. Writes into the geo staging
SQLite DB. Idempotent on PKs: re-running produces zero net changes.

Registered as an enricher under COUNTRY_ENTITY_TYPE in pipeline/enrich.py
(countries are always present in geo DBs; group entities are created here).
"""

from __future__ import annotations

import importlib
from pathlib import Path
from types import ModuleType
from typing import Any

from resolvekit.builder.pipeline.contribution import GraphContribution
from resolvekit.builder.sqlite.context import connect_sqlite
from resolvekit.core.groups import shipped_groups
from resolvekit.core.util.normalization import TextNormalizer

_yaml: ModuleType | None
try:
    _yaml = importlib.import_module("yaml")
except ImportError:  # pragma: no cover - optional dep
    _yaml = None

GEO_ORGANIZATION_ENTITY_TYPE = "geo.organization"
_GROUPS_YAML_PATH = Path(__file__).parent / "data" / "groups.yaml"


def _load_yaml(path: Path) -> dict[str, Any]:
    if _yaml is None:
        raise ImportError(
            "groups enricher requires pyyaml. "
            "Install with: pip install 'resolvekit[data]'"
        )
    with path.open("r", encoding="utf-8") as fh:
        return _yaml.safe_load(fh)


def country_links_to_groups(db_path: Path) -> list[dict[str, str]]:
    """Return the links in *db_path* from countries to groups in the catalogue.

    A group is found by its ID or by the records that stand for it. Regions of
    geography, such as those of UN M.49, stand for no group, so links to them are not
    returned. Neither are links from places or regions.
    """
    groups = shipped_groups()
    with connect_sqlite(db_path) as conn:
        links = conn.execute(
            "SELECT entity_id, relation_type, target_id FROM relations "
            "JOIN entities USING (entity_id) WHERE entity_type = 'geo.country' "
            "AND relation_type IN ('contained_in', 'member_of')"
        ).fetchall()
    return [
        {"entity_id": country, "relation_type": relation, "target_id": target}
        for country, relation, target in links
        if groups.for_entity(target)
    ]


def build_group_contribution(db_path: Path) -> GraphContribution:
    """Compute group entities, aliases, and the country links to remove (pure read).

    Returns a ``GraphContribution``. The caller (pipeline) writes it via
    ``apply_contribution``. Idempotent on re-run.
    """
    contribution = GraphContribution(
        relations_to_delete=country_links_to_groups(db_path)
    )
    normalizer = TextNormalizer()
    for group in _load_yaml(_GROUPS_YAML_PATH).get("groups", []):
        _add_group(contribution, group, normalizer)
    return contribution


def _add_group(
    contribution: GraphContribution, group: dict[str, Any], normalizer: TextNormalizer
) -> None:
    """Add one group's entity and alias rows to *contribution*."""
    if "members" in group:
        raise ValueError(
            f"groups.yaml: {group['id']} has members, which belong in builder/data/groups/"
        )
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
