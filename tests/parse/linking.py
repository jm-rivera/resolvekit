"""Take one detected name through the gates, the lookup and the threshold."""

from resolvekit._core.parse.detect import _LinkedSpan
from resolvekit._core.parse.link import finish_span, gate_span
from resolvekit._core.parse.result import DroppedSpan


def link_span(
    hit, *, backend, base_context, min_score, ctx_cache, include_nil
) -> _LinkedSpan | DroppedSpan:
    """Link one hit as ``parse()`` does, without looking for it in a text."""
    types = (
        backend._runner.store_for_domain(hit.pack_id).entity_types_by_id(
            set(hit.entity_ids)
        )
        if hit.entity_ids
        else {}
    )
    context = gate_span(
        hit,
        backend=backend,
        base_context=base_context,
        ctx_cache=ctx_cache,
        policy=backend._parse_policy_for(hit.pack_id),
        entity_types=frozenset(types.values()),
        ask_blocked=False,
    )
    if isinstance(context, DroppedSpan):
        return context
    return finish_span(
        hit,
        backend._resolve_one(hit.surface, context=context),
        backend=backend,
        min_score=min_score,
        include_nil=include_nil,
    )
