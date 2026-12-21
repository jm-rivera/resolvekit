"""``_snap_dispatch`` — closest-match operator dispatch.

Ranks *query* within the eligible candidate identities. Returns the best match
at or above ``1 - max_distance`` or ``None``.

The public surface lives at :func:`resolvekit.snap` (convenience layer)
and :meth:`Resolver.snap`; both delegate here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from resolvekit.core.api.output_spec import UNSET, apply_output
from resolvekit.core.api.query.context import _normalize_domain
from resolvekit.core.errors import _resolution_error
from resolvekit.core.model import ResolutionStatus
from resolvekit.core.model.entity_attributes import dispatch_pivot

if TYPE_CHECKING:
    from resolvekit.core.api.output_spec import OutputSpec
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.model import EntityRecord, ResolutionContext


def _entity_for_hit(
    resolver: Resolver, entity_id: str, pack_id: str | None
) -> EntityRecord | None:
    if pack_id is not None and pack_id in resolver._runner.available_packs:
        return resolver._runner.store_for_domain(pack_id).get_entity(entity_id)
    return resolver._runner.get_entity(entity_id)


def _apply_to(
    resolver: Resolver,
    entity_id: str,
    to: Any,
    *,
    pack_id: str | None = None,
) -> Any:
    """Fetch entity and apply an explicit ``to=`` pivot.

    Returns ``None`` when the entity is missing or the entity lacks the
    requested output value.  Raises for programming errors (invalid ``to=``
    type, unknown code system) consistent with :func:`dispatch_pivot`.
    """
    if to is None:
        return entity_id
    entity = _entity_for_hit(resolver, entity_id, pack_id)
    if entity is None:
        return None
    return dispatch_pivot(entity, to)


def _candidate_identity(
    resolver: Resolver,
    candidate: str,
    *,
    domains: frozenset[str] | None,
    context: ResolutionContext | None,
) -> tuple[str | None, str] | None:
    """Return the candidate's ID and the pack selected for a label.

    Strings containing ``"/"`` are treated as entity IDs and returned as-is
    (the caller's filter will discard them if they don't exist in the store).
    Plain strings use ordinary label resolution; labels without a single
    resolved entity are skipped.
    """
    if "/" in candidate:
        return None, candidate
    if domains is None and context is None:
        result = resolver._resolve_label(candidate)
    else:
        result = resolver._resolve_label(
            candidate, normalized_domain=domains, context=context
        )
    if result.status == ResolutionStatus.ERROR:
        raise _resolution_error(candidate, result)
    if result.is_resolved and result.entity_id is not None:
        return result.pack_id, result.entity_id
    return None


def _snap_dispatch(
    *,
    resolver: Resolver,
    query: str,
    candidates: list[str],
    max_distance: float,
    to: Any = UNSET,
    domain: str | list[str] | None,
    context: ResolutionContext | None,
    output_spec: OutputSpec | None = None,
) -> Any:
    """Core implementation shared by ``Resolver.snap()`` and ``resolvekit.snap()``.

    Resolution rules (high → low precedence):

    - ``to is UNSET`` and *output_spec* is set → fetch entity, apply the
      compiled output chain via :func:`apply_output` (``scalar=True``).
    - ``to is UNSET`` and no spec → return ``best.entity_id`` (legacy behavior).
    - Explicit ``to`` value (including ``None``) → today's ``dispatch_pivot``
      path; ``None`` returns ``entity_id``.

    Args:
        resolver: The resolver instance to search and fetch entities from.
        query: The query string to match.
        candidates: Entity IDs or free-text labels to constrain the match to.
            Labels are resolved to entity IDs; unresolvable labels are skipped.
        max_distance: Confidence floor; below this threshold returns ``None``.
        to: Explicit pivot target.  Defaults to ``UNSET``; callers that pass
            ``None`` explicitly force entity_id (pre-spec behavior).
        domain: Optional domain filter.
        context: Optional resolution context.
        output_spec: Compiled ``OutputSpec`` from the resolver's default
            output configuration.  Ignored when *to* is not ``UNSET``.

    Returns:
        The closest matching candidate, pivoted according to the active
        output path, or ``None`` when below threshold or entity is missing.
    """
    # Resolve free-text labels to entity IDs; entity IDs pass through unchanged.
    # Unresolvable labels are silently dropped; an empty result returns None early.
    domains = _normalize_domain(domain)
    candidate_set = frozenset(
        eid
        for c in dict.fromkeys(candidates)
        if (eid := _candidate_identity(resolver, c, domains=domains, context=context))
        is not None
    )
    if not candidate_set:
        return None

    min_confidence = 1.0 - max_distance

    # Use the search path to get ranked candidates without a hard decision cut-off.
    all_candidates = resolver._search_internal(
        query,
        top_k=1,
        domain=domain,
        context=context,
        allowed_identities=candidate_set,
    )

    best = None
    best_confidence: float = -1.0
    for c in all_candidates:
        if (c.pack_id, c.entity_id) not in candidate_set and (
            None,
            c.entity_id,
        ) not in candidate_set:
            continue
        conf = c.confidence if c.confidence is not None else 0.0
        if conf < min_confidence:
            continue
        if conf > best_confidence:
            best = c
            best_confidence = conf

    if best is None:
        return None

    # Explicit to= (including None) → dispatch_pivot path.
    if to is not UNSET:
        return _apply_to(resolver, best.entity_id, to, pack_id=best.pack_id)

    # to omitted + spec active → apply compiled output chain.
    if output_spec is not None:
        entity = _entity_for_hit(resolver, best.entity_id, best.pack_id)
        if entity is None:
            return None
        return apply_output(entity, output_spec, scalar=True)

    # to omitted + no spec → entity_id (legacy behavior).
    return best.entity_id
