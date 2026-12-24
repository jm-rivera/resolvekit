"""Take one detected name through the gates, the lookup and the threshold."""

from resolvekit.core.parse.detect import _LinkedSpan
from resolvekit.core.parse.link import finish_span, gate_span
from resolvekit.core.parse.result import DroppedSpan


def link_span(
    hit, *, backend, base_context, confidence_threshold, ctx_cache, include_nil
) -> _LinkedSpan | DroppedSpan:
    """Link one hit as ``parse()`` does, without looking for it in a text."""
    context = gate_span(
        hit, backend=backend, base_context=base_context, ctx_cache=ctx_cache
    )
    if isinstance(context, DroppedSpan):
        return context
    return finish_span(
        hit,
        backend._resolve_one(hit.surface, context=context),
        backend=backend,
        confidence_threshold=confidence_threshold,
        include_nil=include_nil,
    )
