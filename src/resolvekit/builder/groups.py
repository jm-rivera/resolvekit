"""Groups enricher: inject curated group entities and aliases, without members.

Entities and aliases come from ``builder/data/groups.yaml``. The members of a
published group are only in the group catalogue, so the links from countries to
such groups that Data Commons supplies are removed. Writes into the geo staging
SQLite DB. Re-running produces zero net changes.

Registered as an enricher under COUNTRY_ENTITY_TYPE in pipeline/enrich.py
(countries are always present in geo DBs; group entities are created here).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, model_validator

from resolvekit._core.groups import shipped_groups
from resolvekit._core.linking.retired import replacement_of
from resolvekit._core.util.normalization import TextNormalizer
from resolvekit.builder.module_catalog import INTERGOVERNMENTAL_BODIES
from resolvekit.builder.pipeline.contribution import GraphContribution, name_row
from resolvekit.builder.source_files import (
    EntityId,
    IsoDate,
    Name,
    SourceFileError,
    SourceModel,
    read_source,
    repeated_id_problems,
)
from resolvekit.builder.sqlite.context import connect_sqlite

GEO_ORGANIZATION_ENTITY_TYPE = "geo.organization"
_GROUPS_YAML_PATH = Path(__file__).parent / "data" / "groups.yaml"


class MatchableGroup(SourceModel):
    """A group that ``resolve()`` can match. The builder does not read ``attributes``."""

    id: EntityId
    type: str = GEO_ORGANIZATION_ENTITY_TYPE
    module: str = "geo.continental_unions"
    canonical_name: Name
    aliases: tuple[Name, ...] = ()
    valid_from: IsoDate | None = None
    valid_until: IsoDate | None = None
    snapshot: bool = False
    sources: tuple[str, ...] = ()
    attributes: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _has_no_members(cls, data: Any) -> Any:
        if isinstance(data, dict) and "members" in data:
            raise ValueError("members belong in builder/data/groups/. Move them there")
        return data


class _GroupsFile(SourceModel):
    version: int = 1
    generated_from: dict[str, Any] = Field(default_factory=dict)
    groups: tuple[MatchableGroup, ...]


def load_groups(path: Path = _GROUPS_YAML_PATH) -> tuple[MatchableGroup, ...]:
    """Read ``groups.yaml``.

    Raises:
        SourceFileError: If the file breaks a rule. It holds every problem found.
    """
    groups = read_source(path, _GroupsFile).groups
    if problems := repeated_id_problems(path.name, (group.id for group in groups)):
        raise SourceFileError(problems)
    return groups


@lru_cache(maxsize=1)
def _curated_groups() -> tuple[MatchableGroup, ...]:
    return load_groups()


def group_ids_in(module_id: str) -> tuple[str, ...]:
    """Return the IDs of the groups in ``groups.yaml`` that a module has."""
    return tuple(group.id for group in _curated_groups() if group.module == module_id)


def build_type_contribution() -> GraphContribution:
    """Give the bodies in ``geo.regions`` and the curated groups their entity type.

    It also changes a record that an earlier build or Data Commons gave another type.
    """
    types = {
        **dict.fromkeys(INTERGOVERNMENTAL_BODIES, GEO_ORGANIZATION_ENTITY_TYPE),
        **{group.id: group.type for group in _curated_groups()},
    }
    return GraphContribution(
        entity_types=[
            {"entity_id": entity_id, "entity_type": entity_type}
            for entity_id, entity_type in types.items()
        ]
    )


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
        if groups.for_entity(replacement_of(target) or target)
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
    for group in load_groups(_GROUPS_YAML_PATH):
        _add_group(contribution, group, normalizer)
    return contribution


def _add_group(
    contribution: GraphContribution, group: MatchableGroup, normalizer: TextNormalizer
) -> None:
    """Add one group's entity and alias rows to *contribution*."""
    contribution.entities.append(
        {
            "entity_id": group.id,
            "entity_type": group.type,
            "canonical_name": group.canonical_name,
            "canonical_name_norm": normalizer.normalize(group.canonical_name),
            "valid_from": group.valid_from,
            "valid_until": group.valid_until,
            # _core/groups/user_links.py reads this flag from the record's attributes.
            # An existing entity keeps its attrs_json. Snapshot entries must use new
            # groups/* IDs, not Data Commons ones such as EuropeanUnion.
            "attrs_json": '{"snapshot": true}' if group.snapshot else "{}",
        }
    )
    contribution.names.extend(
        name_row(group.id, alias, value_norm=normalizer.normalize(alias))
        for alias in group.aliases
    )
