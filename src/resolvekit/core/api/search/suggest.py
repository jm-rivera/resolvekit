"""``suggest()``: prefix matching, ``to=`` rendering and highlight ranges."""

from __future__ import annotations

import logging
from functools import partial
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from resolvekit.core.api.output_spec import OutputSpec
    from resolvekit.core.api.query.capabilities import CapabilityStep
    from resolvekit.core.api.query.prepare import QueryPreparer
    from resolvekit.core.engine.interfaces import ResolverBackend
    from resolvekit.core.engine.suggest_rank import SuggestCandidate
    from resolvekit.core.model.entity import EntityRecord

from resolvekit.core._retrieval_health import record_retrieval_failure
from resolvekit.core.api.query.context import _normalize_domain
from resolvekit.core.model.query import ResolutionContext
from resolvekit.core.model.result import (
    CandidateEvidenceSummary,
    CandidateSummary,
    MatchClass,
    MatchTier,
    ReasonCode,
    SuggestionResult,
)
from resolvekit.core.renamed import reject_renamed_types

# A shorter normalized prefix returns [] without reading the store.
_MIN_PREFIX_LEN: int = 1

# How closely each kind of match fits the text. A full name is 0, and each wrong
# letter of a fuzzy match adds one.
_LEVELS: dict[MatchClass, int] = {
    MatchClass.EXACT_PREFIX: 1,
    MatchClass.TOKEN_PREFIX: 1,
    MatchClass.INFIX: 2,
    MatchClass.FUZZY: 3,
}

# With this, a search reads as many names of a domain as it can.
_WIDER_TOP_K = 100

logger = logging.getLogger(__name__)


class SuggestFlow:
    """Runs ``suggest()`` for one resolver, which builds it once and reuses it.

    It holds no ``_QueryCache``, so suggestions are never cached.

    Args:
        runner: ``ResolverBackend`` for the suggest fan-out path.
        query_preparer: Normalization helper (shared with ``ResolveFlow``).
        max_query_length: Longest prefix read. Applied before normalization.
    """

    def __init__(
        self,
        *,
        runner: ResolverBackend,
        query_preparer: QueryPreparer,
        max_query_length: int,
    ) -> None:
        self._runner = runner
        self._query_preparer = query_preparer
        self._max_query_length = max_query_length
        # Set once, by the loader, when the selection holds custom capabilities.
        self.capabilities: CapabilityStep | None = None

    def suggest(
        self,
        prefix: str,
        *,
        top_k: int,
        domain: str | list[str] | None,
        entity_type: str | list[str] | None,
        spec: OutputSpec | None,
        fuzzy: Literal["auto", "always", "never"],
        deadline: float | None,
        context: ResolutionContext | None = None,
    ) -> list[SuggestionResult]:
        """Return a ranked suggestion list for *prefix*.

        Unlike ``resolve()``, it raises no verdict. A prefix that matches nothing
        gives ``[]``. ``highlight_ranges`` refer to the rendered ``display``.

        Args:
            prefix: Raw prefix string from the caller.
            top_k: Maximum results to return, clamped to [1, 100].
            domain: Pack filter (same validation as ``resolve()``).
            entity_type: Entity-type filter (e.g. ``"geo.country"``).
            spec: Compiled output for ``display``. ``None`` gives the canonical name.
            fuzzy: Fuzzy policy propagated to the runner.
            deadline: Absolute monotonic deadline. ``None`` means no limit.
            context: The hints that custom capabilities read.

        Returns:
            Sorted ``list[SuggestionResult]``, at most ``top_k`` entries.
        """
        if not isinstance(prefix, str):
            return []
        if not prefix.strip():
            return []

        # Truncate before normalization, so the limit applies to the caller's text.
        raw = prefix[: self._max_query_length]

        from resolvekit.core.util.normalization import NormalizationError

        try:
            norm_result = self._query_preparer.normalize(raw)
        except NormalizationError:
            return []
        query_norm = norm_result.normalized if norm_result else ""
        if not query_norm or len(query_norm) < _MIN_PREFIX_LEN:
            return []

        top_k = max(1, min(top_k, 100))

        entity_type_prefixes: frozenset[str] | None = None
        if entity_type is not None:
            entity_type_prefixes = frozenset(
                {entity_type} if isinstance(entity_type, str) else entity_type
            )
            reject_renamed_types(entity_type_prefixes, argument="entity_type")

        pack_filter = _normalize_domain(domain)

        find = partial(
            self._runner.suggest_prefix,
            query_norm=query_norm,
            entity_type_prefixes=entity_type_prefixes,
            fuzzy=fuzzy,
            deadline=deadline,
            pack_filter=pack_filter,
        )
        candidates = find(top_k=top_k)
        capabilities = self.capabilities
        if candidates and capabilities is not None and capabilities.reranks(None):
            # The order depends on top_k, so the wider search only adds to the first.
            # It returns all that it reads, because the limit of a reranker counts
            # neither the exact matches nor the candidates of other domains.
            found = {c.entity_id: c for c in candidates}
            for more in find(
                top_k=max(_WIDER_TOP_K, capabilities.candidate_limit), _every=True
            ):
                found.setdefault(more.entity_id, more)
            candidates = _rerank(
                raw,
                found,
                capabilities,
                context=context or ResolutionContext(),
                domains=pack_filter or self._runner.available_packs,
                deadline=deadline,
            )[: len(candidates)]

        from resolvekit.core.engine.suggest_rank import ranking_quality

        results: list[SuggestionResult] = []
        for cand in candidates:
            display = _render_display(cand=cand, runner=self._runner, spec=spec)
            highlight_ranges = _compute_highlight_ranges(
                query_norm=query_norm,
                display=display,
                match_class=cand.match_class,
            )
            results.append(
                SuggestionResult(
                    entity_id=cand.entity_id,
                    canonical_name=cand.canonical_name,
                    entity_type=cand.entity_type,
                    pack_id=cand.pack_id,
                    match_class=cand.match_class,
                    fuzzy_score=(
                        cand.match_score
                        if cand.match_class == MatchClass.FUZZY
                        else None
                    ),
                    ranking_quality=ranking_quality(cand.entity_type),
                    display=display,
                    highlight_ranges=highlight_ranges,
                )
            )

        return results


def _rerank(
    text: str,
    found: dict[str, SuggestCandidate],
    capabilities: CapabilityStep,
    *,
    context: ResolutionContext,
    domains: frozenset[str],
    deadline: float | None,
) -> list[SuggestCandidate]:
    """Return the candidates in the order of the rerankers.

    The first order stands if one fails, because a typeahead has to show something.
    """
    try:
        ranking = capabilities.rerank_suggestions(
            text,
            [_summary(candidate) for candidate in found.values()],
            {entity_id: _level(candidate) for entity_id, candidate in found.items()},
            context=context,
            domains=domains,
            deadline=deadline,
        )
    except TimeoutError:
        logger.warning("suggest() ran out of time for its rerankers")
        record_retrieval_failure(ReasonCode.TIMEOUT)
        return list(found.values())
    if ranking.failed is not None:
        record_retrieval_failure(ReasonCode.CAPABILITY_FAILED)
        return list(found.values())
    order = [candidate.entity_id for candidate in ranking.candidates]
    if ranking.answer is not None:
        order = [ranking.answer.entity_id, *order]
    return [found[entity_id] for entity_id in dict.fromkeys(order)]


def _level(candidate: SuggestCandidate) -> int:
    if candidate.exact_match:
        return 0
    return _LEVELS[candidate.match_class] + candidate.typo_count


def _summary(candidate: SuggestCandidate) -> CandidateSummary:
    tier = None  # No tier stands for the start of a name.
    if candidate.exact_match:
        tier = MatchTier.EXACT_NAME
    elif candidate.match_class is MatchClass.FUZZY:
        tier = MatchTier.FUZZY
    evidence = CandidateEvidenceSummary(
        source_name="suggest",
        matched_field="name",
        matched_value=candidate.matched_value,
    )
    return CandidateSummary(
        entity_id=candidate.entity_id,
        canonical_name=candidate.canonical_name,
        entity_type=candidate.entity_type,
        pack_id=candidate.pack_id,
        match_tier=tier,
        top_evidence=(evidence,),
    )


def _render_display(
    *,
    cand: SuggestCandidate,
    runner: ResolverBackend,
    spec: OutputSpec | None,
) -> str | None:
    """Render the ``display`` field for *cand*.

    The spec is the call's ``to=``. Without it, ``display`` is
    ``canonical_name``.
    """
    if spec is None:
        return cand.canonical_name

    entity: EntityRecord | None = cand._record
    if entity is None:
        entity = runner.get_entity(cand.entity_id)
    if entity is None:
        return cand.canonical_name

    from resolvekit.core.api.output_spec import apply_output

    return apply_output(entity, spec)


def _compute_highlight_ranges(
    *,
    query_norm: str,
    display: str | None,
    match_class: MatchClass,
) -> list[tuple[int, int]]:
    """Compute ``highlight_ranges`` for *display* given the normalized query.

    Fuzzy matches have no reliable literal span, so they get an empty list.
    Other matches are located the way ``suggest_rank.name_match`` classifies
    them: case, accents and punctuation are ignored, and a word start is
    preferred over the middle of a word.

    Returns Unicode **code-point** offsets (NOT UTF-16), end-exclusive,
    into *display*.  JS/browser callers must convert.
    """
    if match_class == MatchClass.FUZZY:
        return []

    if not display:
        return []

    from resolvekit.core.engine.suggest_rank import match_text, match_text_with_offsets

    query_text = match_text(query_norm)
    if not query_text:
        return []

    text, offsets = match_text_with_offsets(display)
    # The leading space makes the padded index equal the index in ``text``.
    pos = f" {text}".find(f" {query_text}")
    if pos == -1:
        pos = text.find(query_text)
    if pos == -1:
        return []
    return [(offsets[pos], offsets[pos + len(query_text) - 1] + 1)]
