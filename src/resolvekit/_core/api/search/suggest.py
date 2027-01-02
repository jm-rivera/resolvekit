"""``suggest()``: prefix matching, ``to=`` rendering and highlight ranges."""

from __future__ import annotations

import unicodedata
from collections.abc import Callable
from functools import partial
from itertools import chain, permutations
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from resolvekit._core.api.output_spec import OutputSpec
    from resolvekit._core.api.query.capabilities import CapabilityStep
    from resolvekit._core.api.query.prepare import QueryPreparer
    from resolvekit._core.engine.interfaces import ResolverBackend
    from resolvekit._core.engine.suggest_rank import SuggestCandidate
    from resolvekit._core.model.entity import EntityRecord

from resolvekit._core._retrieval_health import record_retrieval_failure
from resolvekit._core.api.query.context import _normalize_domain
from resolvekit._core.engine.multi_runner import scoped
from resolvekit._core.engine.suggest_rank import sort_key
from resolvekit._core.matching import NATIONAL_TYPES
from resolvekit._core.model.query import Query, ResolutionContext
from resolvekit._core.model.result import (
    CandidateEvidenceSummary,
    CandidateSummary,
    MatchClass,
    MatchTier,
    ReasonCode,
    SuggestionResult,
)
from resolvekit._core.util.name_forms import (
    name_and_short_name,
    other_forms,
    plain_text,
    without_closing_marks,
)
from resolvekit._core.util.normalization import NormalizationError, match_text

# A shorter text with a raised digit can be a unit, such as "m\u00b2".
_SHORTEST_MARKED = 4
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

# Three words have six orders, and each one is a search.
_MOST_WORDS_REORDERED = 3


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
        entity_types: frozenset[str] | None,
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
            entity_types: Entity types to keep, with their subtypes.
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

        query_norm = self._normalized(raw)
        if len(query_norm) < _MIN_PREFIX_LEN:
            return []

        top_k = max(1, min(top_k, 100))

        pack_filter = _normalize_domain(domain)

        find = partial(
            self._runner.suggest_prefix,
            entity_type_prefixes=entity_types,
            fuzzy=fuzzy,
            deadline=deadline,
            pack_filter=pack_filter,
        )
        candidates = find(query_norm=query_norm, top_k=top_k)
        literals = _literals(candidates)
        prepare = self._query_preparer.prepare_query
        named = (
            self._runner.suggest_named(
                *prepare(
                    raw, ResolutionContext(entity_types=entity_types), pack_filter
                ),
                fuzzy=fuzzy,
                deadline=deadline,
            )
            if entity_types != frozenset() and (not literals or _can_come_first(raw))
            else []
        )
        if not literals:
            if found := self._in_other_forms(raw, query_norm, find, top_k=top_k):
                query_norm, candidates = found
                literals = _literals(candidates)
            if not literals and (not candidates or (named and named[0].exact_match)):
                candidates = named
        known = {c.entity_id: c for c in literals}
        first = _named_first(raw, named)
        if first:
            # A name that was read without a typo leaves out the names that need one.
            others = (
                literals if first[0].match_class is not MatchClass.FUZZY else candidates
            )
            first = [known.get(c.entity_id, c) for c in first]
            candidates = _merged(first, others)
            if _has_second_name(raw) and not any(
                match_text(c.matched_value) == match_text(raw) for c in first
            ):
                # A longer name that holds both parts with their marks is the one being
                # typed: "Core resources - dev".
                typed = [c for c in literals if c.literal_match]
                candidates = _merged(typed, candidates)
        candidates = candidates[:top_k]
        # The text holds the names of these. The names of the others hold the text.
        whole_names = {
            c.entity_id: c.matched_value_norm for c in named if c.entity_id not in known
        }
        candidates = self._with_code(
            *prepare(raw, ResolutionContext(), pack_filter),
            candidates,
            top_k=top_k,
            entity_types=entity_types,
            deadline=deadline,
        )
        capabilities = self.capabilities
        if candidates and capabilities is not None and capabilities.reranks(None):
            # The order depends on top_k, so the wider search only adds to the first.
            # It returns all that it reads, because the limit of a reranker counts
            # neither the exact matches nor the candidates of other domains.
            found = {c.entity_id: c for c in candidates}
            for more in find(
                query_norm=query_norm,
                top_k=max(_WIDER_TOP_K, capabilities.candidate_limit),
                _every=True,
            ):
                found.setdefault(more.entity_id, more)
            candidates = _rerank(
                raw,
                found,
                capabilities,
                context=context or ResolutionContext(),
                domains=scoped(self._runner, pack_filter, ResolutionContext())[0]
                or self._runner.available_packs,
                deadline=deadline,
            )[: len(candidates)]

        results: list[SuggestionResult] = []
        for cand in candidates:
            display = _render_display(cand=cand, runner=self._runner, spec=spec)
            highlight_ranges = _compute_highlight_ranges(
                query_norm=whole_names.get(cand.entity_id, query_norm),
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
                    ranking_quality="ranked" if cand.ranked else "unranked",
                    display=display,
                    highlight_ranges=highlight_ranges,
                    matched_name=cand.matched_value,
                )
            )

        return results

    def _in_other_forms(
        self,
        raw: str,
        query_norm: str,
        find: Callable[..., list[SuggestCandidate]],
        *,
        top_k: int,
    ) -> tuple[str, list[SuggestCandidate]] | None:
        """Search for *raw* as a name or its start is written elsewhere: "N Kor".

        Returns the normalized form that was found, and its candidates.
        """
        # A name can be stored in full-width letters, so the text as typed comes first.
        plain = plain_text(raw)
        bare = without_closing_marks(plain)
        marked = (bare,) if len(bare) >= _SHORTEST_MARKED else ()
        forms = [(plain,), marked, *other_forms(plain), _reordered(plain)]
        for form in dict.fromkeys(chain.from_iterable(forms)):
            text = self._normalized(form)
            if not text or text == query_norm:
                continue
            if found := find(query_norm=text, top_k=top_k, fuzzy="never"):
                return text, found
        text = self._normalized(plain)
        if (
            text
            and text != query_norm
            and (found := find(query_norm=text, top_k=top_k))
        ):
            return text, found
        return None

    def _with_code(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[SuggestCandidate],
        *,
        top_k: int,
        entity_types: frozenset[str] | None,
        deadline: float | None,
    ) -> list[SuggestCandidate]:
        """Put the entities whose code is the text before the other candidates.

        "CHE" is Switzerland, and also the start of an old name of Czechia.
        """
        owners = self._runner.suggest_code(
            query, context, entity_type_prefixes=entity_types, deadline=deadline
        )
        if not owners:
            return candidates
        named = {candidate.entity_id: candidate for candidate in candidates}
        codes = {
            owner.entity_id: min(owner, named.get(owner.entity_id, owner), key=sort_key)
            for owner in owners
        }
        return list({**codes, **named, **codes}.values())[:top_k]

    def _normalized(self, text: str) -> str:
        """Return *text* normalized, or an empty text if nothing is left of it."""
        try:
            return self._query_preparer.normalize(text).normalized
        except NormalizationError:
            return ""


def _literals(candidates: list[SuggestCandidate]) -> list[SuggestCandidate]:
    return [c for c in candidates if c.match_class is not MatchClass.FUZZY]


def _has_second_name(text: str) -> bool:
    return name_and_short_name(_bare(text)) is not None


def _bare(text: str) -> str:
    return without_closing_marks(plain_text(text))


def _can_come_first(text: str) -> bool:
    """Whether what *text* names can come before the names that hold the text.

    That takes a second name in the text, or an acronym, which is one word.
    """
    return _has_second_name(text) or len(text.split()) == 1


def _named_first(text: str, named: list[SuggestCandidate]) -> list[SuggestCandidate]:
    """Return those of *named* that come before the names that hold the text.

    These are the answers to a name with a second name, as in "India (IN)", which is
    also the start of "India (incl. Sikkim)" without its marks, and a body of one
    country whose acronym is its own: "CIDA", but not "FIN".
    """
    if _has_second_name(text):
        return named[:1] if named and named[0].typo_count else named
    return [
        c
        for c in named
        if len(named) == 1
        and c.entity_type in NATIONAL_TYPES
        and match_text(c.matched_value) == match_text(text)
    ]


def _merged(
    first: list[SuggestCandidate], others: list[SuggestCandidate]
) -> list[SuggestCandidate]:
    """Return *first* and then those of *others* that are other entities."""
    ids = {candidate.entity_id for candidate in first}
    return [*first, *(c for c in others if c.entity_id not in ids)]


def _reordered(text: str) -> tuple[str, ...]:
    """Return *text* with its words in each other order: "States United"."""
    words = text.split()
    if not 1 < len(words) <= _MOST_WORDS_REORDERED:
        return ()
    return tuple(" ".join(order) for order in permutations(words))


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
    if candidate.is_code:
        tier = MatchTier.EXACT_CODE
    elif candidate.exact_match:
        tier = MatchTier.EXACT_NAME
    elif candidate.match_class is MatchClass.FUZZY:
        tier = MatchTier.FUZZY
    evidence = CandidateEvidenceSummary(
        source_name="suggest",
        matched_field="code" if candidate.is_code else "name",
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

    from resolvekit._core.api.output_spec import apply_output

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
    preferred over the middle of a word. The middle counts only for a match there, since
    a match at the start of an alias is not one in *display*.

    Returns Unicode **code-point** offsets (NOT UTF-16), end-exclusive,
    into *display*.  JS/browser callers must convert.
    """
    if match_class == MatchClass.FUZZY:
        return []

    if not display:
        return []

    from resolvekit._core.engine.suggest_rank import match_text_with_offsets

    query_text = match_text(query_norm)
    if not query_text:
        return []

    text, offsets = match_text_with_offsets(display)
    # The leading space makes the padded index equal the index in ``text``.
    pos = f" {text}".find(f" {query_text}")
    if pos == -1 and match_class == MatchClass.INFIX:
        pos = text.find(query_text)
    if pos == -1:
        return []
    end = offsets[pos + len(query_text) - 1] + 1
    # The accents and vowel signs of the last letter can be separate characters,
    # which matching leaves out.
    while end < len(display) and unicodedata.category(display[end])[0] == "M":
        end += 1
    return [(offsets[pos], end)]
