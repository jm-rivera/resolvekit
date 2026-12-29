"""``_snap_dispatch`` — closest-match operator dispatch.

Ranks *query* within the eligible candidate identities. Returns the best match
at or above ``1 - max_distance`` or ``None``.

The public surface lives at :func:`resolvekit.snap` (convenience layer)
and :meth:`Resolver.snap`; both delegate here.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

from resolvekit.core.api.output_spec import apply_output, apply_target
from resolvekit.core.api.query.context import _normalize_domain
from resolvekit.core.api.search.ranked import decide_among
from resolvekit.core.config import UNSET
from resolvekit.core.errors import _resolution_error
from resolvekit.core.linking.retired import replacement_of
from resolvekit.core.model import MatchTier, ResolutionStatus

if TYPE_CHECKING:
    from resolvekit.core.api.output_spec import OutputSpec
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.model import (
        CandidateSummary,
        EntityRecord,
        ResolutionContext,
        ResolutionResult,
    )

# The default ``max_distance``. A caller who passes a larger one has asked for
# loose matches, so only the score floor applies.
_DEFAULT_MAX_DISTANCE = 0.5

# "republic" is 0.73 similar to "czech republic"; "amber trail" is 0.88 similar
# to "amber trail 74".
_MIN_NAME_SIMILARITY = 0.75

_EXACT_TIERS = frozenset({MatchTier.EXACT_CODE, MatchTier.EXACT_NAME})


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

    Returns ``None`` when the entity is missing. Otherwise follows the rules of
    :func:`apply_target` for a single value, as ``resolve(to=)`` does.
    """
    if to is None:
        return entity_id
    entity = _entity_for_hit(resolver, entity_id, pack_id)
    if entity is None:
        return None
    return apply_target(
        entity,
        to,
        known_systems=resolver.code_systems(),
        known_attributes=resolver._attribute_names,
    )


def _candidate_identity(
    resolver: Resolver,
    candidate: str,
    *,
    domains: frozenset[str] | None,
    context: ResolutionContext | None,
    deadline: float | None,
) -> tuple[str | None, str] | None:
    """Return the candidate's ID and the pack selected for a label.

    Strings containing ``"/"`` are treated as entity IDs. A retired ID becomes the
    ID that replaced it. The caller's filter discards an ID that no store has.
    Plain strings use ordinary label resolution; labels without a single
    resolved entity are skipped.
    """
    if "/" in candidate:
        if replacement_of(candidate) is not None:
            entity = resolver._runner.get_entity(candidate)
            candidate = candidate if entity is None else entity.entity_id
        return None, candidate
    if domains is None and context is None and deadline is None:
        result = resolver._resolve_label(candidate)
    else:
        result = resolver._resolve_label(
            candidate, normalized_domain=domains, context=context, deadline=deadline
        )
    if result.status == ResolutionStatus.ERROR:
        raise _resolution_error(candidate, result)
    if result.is_resolved and result.entity_id is not None:
        return result.pack_id, result.entity_id
    return None


def _query_and_names(
    resolver: Resolver, query: str, hit: CandidateSummary
) -> tuple[str, set[str]]:
    """Return *query* as the hit's pack normalizes it, and the hit's own names."""
    entity = _entity_for_hit(resolver, hit.entity_id, hit.pack_id)
    # Packs normalize the output of the resolver's own normalizer.
    prepared = resolver._normalize(query).normalized
    query_norm = resolver._normalize(prepared, hit.pack_id).normalized
    if entity is None:
        return query_norm, set()
    return query_norm, {
        entity.canonical_name_norm,
        *(name.value_norm for name in entity.names),
    }


def _is_similar(query_norm: str, names: set[str]) -> bool:
    """Return whether any of *names* is close to the whole query."""
    from rapidfuzz import fuzz, process, utils

    return (
        process.extractOne(
            query_norm,
            names,
            scorer=fuzz.token_sort_ratio,
            processor=utils.default_process,
            score_cutoff=100 * _MIN_NAME_SIMILARITY,
        )
        is not None
    )


def _is_exact(hit: CandidateSummary) -> bool:
    return hit.match_tier in _EXACT_TIERS and not hit.is_spelling_correction


def _is_named(resolver: Resolver, query: str, hit: CandidateSummary) -> bool:
    """Return whether the query is a code or name of the hit."""
    if _is_exact(hit):
        return True
    # The hit may report a weaker tier when another entity shares the name.
    query_norm, names = _query_and_names(resolver, query, hit)
    return query_norm in names


def _names_several(
    resolver: Resolver,
    query: str,
    best: CandidateSummary,
    ranked: list[CandidateSummary],
) -> bool:
    """Return whether the query is a code or name of *best* and of another hit."""
    rivals = [
        hit
        for hit in ranked
        if hit.entity_id != best.entity_id
        and (_is_exact(hit) or hit.match_tier is best.match_tier)
    ]
    return (
        bool(rivals)
        and _is_named(resolver, query, best)
        and any(_is_named(resolver, query, hit) for hit in rivals)
    )


def _decide_as_resolve(
    resolver: Resolver,
    query: str,
    *,
    candidates: frozenset[tuple[str | None, str]],
    domain: str | list[str] | None,
    context: ResolutionContext | None,
    deadline: float | None,
) -> ResolutionResult | None:
    """Return what ``resolve()`` would answer if only the candidates existed.

    Returns None for a backend that cannot limit its search.
    """
    result = decide_among(
        resolver._runner,
        resolver._query_preparer,
        query,
        domain=domain,
        context=context,
        allowed_identities=candidates,
        deadline=deadline,
    )
    if result is None:
        return None
    if result.status is ResolutionStatus.ERROR:
        raise _resolution_error(query, result)
    policy = resolver._match_rules(None, UNSET).get("policy")
    if policy is None:
        return result
    return policy.apply(result, get_entity=resolver._code_lookup.get_entity)


def _is_candidate(
    hit: CandidateSummary, candidates: frozenset[tuple[str | None, str]]
) -> bool:
    return not candidates.isdisjoint(
        {(hit.pack_id, hit.entity_id), (None, hit.entity_id)}
    )


def _is_plausible(
    resolver: Resolver,
    query: str,
    hit: CandidateSummary,
    *,
    unrestricted: list[CandidateSummary],
    candidates: frozenset[tuple[str | None, str]],
) -> bool:
    """Judge an inexact hit against the search without the candidate restriction.

    Score reflects rank among the candidates, so a lone candidate scores
    well on one shared word. A query equal to one of the hit's own names passes.
    Any other must not name another entity exactly, and must resemble the hit's
    name or lead to it in an ordinary search.
    """
    from resolvekit.core.engine.multi_runner import MAX_CANDIDATES_PER_PACK

    query_norm, names = _query_and_names(resolver, query, hit)
    # The hit may report a weaker tier when another entity shares the name.
    if query_norm in names:
        return True
    if any(
        _is_exact(other) and not _is_candidate(other, candidates)
        for other in unrestricted
    ):
        return False
    same_pack = [other for other in unrestricted if other.pack_id == hit.pack_id]
    preview = same_pack[:MAX_CANDIDATES_PER_PACK]
    return any(other.entity_id == hit.entity_id for other in preview) or _is_similar(
        query_norm, names
    )


def _snap_dispatch(
    *,
    resolver: Resolver,
    query: str,
    candidates: list[str],
    max_distance: float,
    to: Any = None,
    domain: str | list[str] | None,
    context: ResolutionContext | None,
    output_spec: OutputSpec | None = None,
    deadline: float | None = None,
) -> Any:
    """Core implementation shared by ``Resolver.snap()`` and ``resolvekit.snap()``.

    Args:
        resolver: The resolver instance to search and fetch entities from.
        query: The query string to match.
        candidates: Entity IDs or free-text labels to constrain the match to.
            Labels are resolved to entity IDs; unresolvable labels are skipped.
        max_distance: Score floor; below this threshold returns ``None``.
            Up to the default, an inexact match must also pass
            :func:`_is_plausible`.
        to: Output to read from the match. ``None`` returns its entity ID.
        domain: Optional domain filter.
        context: Optional resolution context.
        output_spec: Compiled output of a view. It replaces *to*.
        deadline: Monotonic time by which the match must be found.

    Returns:
        The entity ID or output of the closest matching candidate, or ``None``
        when below threshold or entity is missing.

    Raises:
        ResolutionError: If the lookup of a candidate label fails or times out, or
            if nothing matches and part of the search failed.
        TimeoutError: If a search passes *deadline*.
    """
    # Resolve free-text labels to entity IDs; entity IDs pass through unchanged.
    # Unresolvable labels are silently dropped; an empty result returns None early.
    domains = _normalize_domain(domain)
    candidate_set = frozenset(
        eid
        for c in dict.fromkeys(candidates)
        if (
            eid := _candidate_identity(
                resolver, c, domains=domains, context=context, deadline=deadline
            )
        )
        is not None
    )
    if not candidate_set:
        return None

    min_score = 1.0 - max_distance

    failed: list[ResolutionResult] = []
    # Use the search path to get ranked candidates without a hard decision cut-off.
    ranked = resolver._search_internal(
        query,
        # A rejected leader must not hide the next candidate. An ID can match
        # once per pack.
        top_k=len(candidate_set) * max(1, len(resolver._runner.available_packs)),
        domain=domain,
        context=context,
        allowed_identities=candidate_set,
        with_records=False,
        deadline=deadline,
        failed=failed,
    )
    best = None
    unrestricted: list[CandidateSummary] | None = None
    for hit in ranked:
        if not _is_candidate(hit, candidate_set):
            continue
        if (hit.score or 0.0) < min_score:
            continue
        # A backend outside the package may not report a tier.
        if (
            max_distance <= _DEFAULT_MAX_DISTANCE
            and hit.match_tier is not None
            and not _is_exact(hit)
        ):
            if unrestricted is None:
                unrestricted = resolver._search_internal(
                    query,
                    top_k=sys.maxsize,
                    domain=domain,
                    context=context,
                    with_records=False,
                    deadline=deadline,
                    failed=failed,
                )
            if not _is_plausible(
                resolver,
                query,
                hit,
                unrestricted=unrestricted,
                candidates=candidate_set,
            ):
                continue
        best = hit
        break

    if best is None and failed:
        raise _resolution_error(query, failed[0])
    if best is None:
        return None
    entity_id, pack_id = best.entity_id, best.pack_id
    if _names_several(resolver, query, best, ranked):
        decision = _decide_as_resolve(
            resolver,
            query,
            candidates=candidate_set,
            domain=domain,
            context=context,
            deadline=deadline,
        )
        if (
            decision is None
            or decision.is_ambiguous
            or (decision.is_resolved and (decision.score or 0.0) < min_score)
        ):
            return None
        if decision.entity_id is not None:
            entity_id, pack_id = decision.entity_id, decision.pack_id

    if output_spec is None:
        return _apply_to(resolver, entity_id, to, pack_id=pack_id)
    entity = _entity_for_hit(resolver, entity_id, pack_id)
    if entity is None:
        return None
    return apply_output(entity, output_spec)
