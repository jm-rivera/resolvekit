"""Entity-validity enricher: apply valid_from / valid_until to existing entities.

Reads ``builder/data/entity_validity.yaml`` and produces UPDATE records for
entities in the staging DB. Each entry carries ``entity_id``,
``valid_from``, and ``valid_until`` (ISO date strings or None). ``succeeded_by`` adds a
relation to the record that takes the place of the entity from ``valid_until`` on.

Registered as an enricher under COUNTRY_ENTITY_TYPE in pipeline/enrich.py.
Idempotent: fixed-value UPDATEs produce zero net change on re-run.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from pathlib import Path
from typing import Any, Self

from pydantic import Field, model_validator

from resolvekit._core.linking.record_links import SUCCEEDED_BY
from resolvekit.builder.pipeline.contribution import GraphContribution, relation_row
from resolvekit.builder.source_files import (
    EntityId,
    IsoDate,
    SourceFileError,
    SourceModel,
    read_source,
    repeated_id_problems,
)
from resolvekit.builder.sqlite.context import connect_sqlite

logger = logging.getLogger(__name__)

_ENTITY_VALIDITY_YAML_PATH = Path(__file__).parent / "data" / "entity_validity.yaml"


class _Validity(SourceModel):
    """The dates of one entity. ``canonical_name`` and ``sources`` are for readers."""

    entity_id: EntityId
    canonical_name: str | None = None
    valid_from: IsoDate | None = None
    valid_until: IsoDate | None = None
    succeeded_by: EntityId | None = None
    sources: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.valid_from and self.valid_until and self.valid_from >= self.valid_until:
            raise ValueError("valid_until must be later than valid_from")
        if self.succeeded_by and not self.valid_until:
            raise ValueError("succeeded_by needs valid_until")
        return self


class _ValidityFile(SourceModel):
    version: int = 1
    generated_from: dict[str, Any] = Field(default_factory=dict)
    entities: tuple[_Validity, ...] = ()


def load_validity() -> tuple[_Validity, ...]:
    """Read ``entity_validity.yaml``.

    Raises:
        SourceFileError: If the file breaks a rule. It holds every problem found.
    """
    path = _ENTITY_VALIDITY_YAML_PATH
    entries = read_source(path, _ValidityFile).entities
    if problems := repeated_id_problems(path.name, (one.entity_id for one in entries)):
        raise SourceFileError(problems)
    return entries


def unknown_validity_ids(known: Collection[str]) -> list[str]:
    """Report the entity IDs of the file that are not among the *known* countries."""
    return [
        f"{_ENTITY_VALIDITY_YAML_PATH.name}: {entry.entity_id}: the countries "
        f"pack has no {entity_id}. Correct the ID"
        for entry in load_validity()
        for entity_id in (entry.entity_id, entry.succeeded_by)
        if entity_id is not None and entity_id not in known
    ]


def build_entity_validity_contribution(db_path: Path) -> GraphContribution:
    """Compute the dates and successors of existing entities (pure read).

    Returns a ``GraphContribution`` with ``entity_validity_updates`` and ``relations``.
    The pipeline writes them with ``apply_contribution``. Idempotent on re-run.

    Entries whose ``entity_id`` is absent from the DB are counted and logged as
    warnings, since the fault is in the curated file and the build can continue.
    """
    entries = load_validity()
    if not entries:
        return GraphContribution()

    with connect_sqlite(db_path) as conn:
        present_ids: set[str] = {
            str(row[0])
            for row in conn.execute("SELECT entity_id FROM entities").fetchall()
        }

    updates: list[dict[str, Any]] = []
    successors: list[dict[str, Any]] = []
    missing_count = 0
    for entry in entries:
        entity_id = entry.entity_id
        if entity_id not in present_ids:
            missing_count += 1
            logger.warning(
                "entity_validity enricher: entity_id %r not found in DB — skipping",
                entity_id,
            )
            continue
        updates.append(
            {
                "entity_id": entity_id,
                "valid_from": entry.valid_from,
                "valid_until": entry.valid_until,
            }
        )

        if entry.succeeded_by:
            successors.append(
                relation_row(
                    entity_id,
                    SUCCEEDED_BY,
                    entry.succeeded_by,
                    valid_from=entry.valid_until,
                )
            )

    if missing_count:
        logger.warning(
            "entity_validity enricher: %d entr%s had no matching entity in DB",
            missing_count,
            "y" if missing_count == 1 else "ies",
        )

    return GraphContribution(entity_validity_updates=updates, relations=successors)
