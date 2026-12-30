"""Outputs of parsed mentions."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from resolvekit._core.api.output_spec import OutputSpec
    from resolvekit._core.engine.interfaces import ResolverBackend
    from resolvekit._core.model import EntityRecord
    from resolvekit._core.parse.result import ParsedEntity


def apply_to_pivot(
    entities: list[ParsedEntity],
    spec: OutputSpec | None,
    *,
    runner: ResolverBackend,
) -> list[ParsedEntity]:
    """Read an output of each RESOLVED entity in *entities*.

    Entities are read from their own pack. If ``runner.store_for_domain`` cannot
    serve a pack, they are read one at a time with ``runner.get_entity``.

    Args:
        entities: List of ``ParsedEntity`` objects from the engine.
        spec: Compiled ``to=``, or ``None`` for no output.
        runner: ``ResolverBackend`` supplying ``store_for_domain`` /
            ``get_entity``.

    Returns:
        *entities* itself if ``spec`` is None. Otherwise a new list, in which each
        resolved entity whose record is found is a copy with ``output`` set.
    """
    if spec is None:
        return entities

    import dataclasses

    from resolvekit._core.api.output_spec import apply_output
    from resolvekit._core.model.result import ResolutionStatus

    ids_by_pack: dict[str, dict[str, None]] = {}
    for e in entities:
        if e.status == ResolutionStatus.RESOLVED and e.entity_id is not None:
            pack = e.pack_id or ""
            ids_by_pack.setdefault(pack, {})[e.entity_id] = None

    records: dict[str, dict[str, EntityRecord]] = {}
    for pack, eids in ids_by_pack.items():
        try:
            store = runner.store_for_domain(pack)
            records[pack] = store.bulk_get_entities(list(eids))
        except (ValueError, AttributeError):
            records[pack] = {}
            for eid in eids:
                rec = runner.get_entity(eid)
                if rec is not None:
                    records[pack][eid] = rec

    result: list[ParsedEntity] = []
    for e in entities:
        if e.status != ResolutionStatus.RESOLVED or e.entity_id is None:
            result.append(e)
            continue
        entity_record = records[e.pack_id or ""].get(e.entity_id)
        if entity_record is None:
            result.append(e)
            continue
        output_val = apply_output(entity_record, spec)
        result.append(dataclasses.replace(e, output=output_val))
    return result
