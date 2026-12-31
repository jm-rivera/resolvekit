"""The implementation of ``snap()``.

Ranks *query* within the eligible candidate identities. Returns the best match
at or above ``1 - max_distance`` or ``None``.

The public surface lives at :func:`resolvekit.snap` (convenience layer)
and :meth:`Resolver.snap`; both delegate here.
"""

from __future__ import annotations

import re
import sys
import unicodedata
from functools import partial
from typing import TYPE_CHECKING, Any, NamedTuple

from resolvekit._core.api.output_spec import apply_output, apply_target
from resolvekit._core.api.query.context import _normalize_domain
from resolvekit._core.api.search.ranked import decide_among
from resolvekit._core.config import UNSET
from resolvekit._core.engine.multi_runner import MultiPackRunner
from resolvekit._core.engine.tier_utils import is_exact
from resolvekit._core.errors import _resolution_error
from resolvekit._core.linking.exact_code import check_deadline
from resolvekit._core.linking.retired import replacement_of
from resolvekit._core.model import MatchTier, ResolutionContext, ResolutionStatus
from resolvekit._core.util.lookup_input import coerce_lookup_input
from resolvekit._core.util.name_forms import plain_text
from resolvekit._core.util.name_words import (
    has_number_or_direction,
    other_word,
    replaced_part,
    with_capital_letters,
)
from resolvekit._core.util.normalization import (
    NormalizationError,
    straighten_punctuation,
)

if TYPE_CHECKING:
    from resolvekit._core.api.output_spec import OutputSpec
    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.model import (
        CandidateSummary,
        EntityRecord,
        ResolutionResult,
    )

# A pack or None for any, and an entity ID.
type _Identity = tuple[str | None, str]

# An alpha-2 code in capitals. In small letters it is mostly an ordinary word.
_ISO2 = re.compile("[A-Z]{2}")

# The default ``max_distance``. A caller who passes a larger one has asked for
# loose matches, so only the score floor applies.
_DEFAULT_MAX_DISTANCE = 0.5

# "republic" is 0.73 similar to "czech republic"; "amber trail" is 0.88 similar
# to "amber trail 74".
_MIN_NAME_SIMILARITY = 0.75

# "USSA" is one letter from "USA". Text of three letters is as close to codes that
# it has nothing to do with: "RSG" is 0.8 similar to "rs".
_MIN_SIMILAR_LETTERS = 4

# resolve() needs the same score. "Insulin" leads to "Cookinseln" with 0.53.
_MIN_CORRECTED_LEAD_SCORE = 0.7


def _entity_for_hit(
    resolver: Resolver, entity_id: str, pack_id: str | None
) -> EntityRecord | None:
    if pack_id is not None and pack_id in resolver._runner.available_packs:
        return resolver._runner.store_for_domain(pack_id).get_entity(entity_id)
    return resolver._runner.get_entity(entity_id)


def _from_iso2(
    resolver: Resolver,
    label: str,
    *,
    domains: frozenset[str] | None,
    context: ResolutionContext | None,
    deadline: float | None,
) -> ResolutionResult | None:
    """Read a label as an ISO two-letter code, or return None if it cannot be one.

    "NA" stands for a missing value in a column, and for Namibia in a list that the
    caller wrote.
    """
    if not _ISO2.fullmatch(label) or "iso2" not in resolver.code_systems():
        return None
    return resolver._code_lookup.resolve(
        label,
        "iso2",
        domains=domains,
        context=resolver._query_preparer.effective_context(context),
        deadline=deadline,
    )


def _named(
    resolver: Resolver,
    label: str,
    *,
    domains: frozenset[str] | None,
    context: ResolutionContext | None,
    deadline: float | None,
) -> list[_Identity]:
    """Return every entity that has *label* as its name or code.

    A blocked label such as "Other" names nothing, even if a record is called so.
    """
    runner = resolver._runner
    if not isinstance(runner, MultiPackRunner) or resolver._resolve_flow.is_blocked(
        label
    ):
        return []
    try:
        query, effective = resolver._query_preparer.prepare_query(
            label, context, domains
        )
    except NormalizationError:
        return []
    stored = runner.stored_text(query, effective, deadline=deadline)
    owners: list[_Identity] = [
        (owner.pack_id, owner.entity_id) for owner in stored.owners
    ]
    if owners:
        return owners
    coded = _from_iso2(
        resolver, label, domains=domains, context=context, deadline=deadline
    )
    if coded is not None and coded.status is ResolutionStatus.ERROR:
        raise _resolution_error(label, coded)
    if coded is None or coded.entity_id is None:
        return []
    return [(coded.pack_id, coded.entity_id)]


def _resolve_label(
    resolver: Resolver,
    label: str,
    *,
    domains: frozenset[str] | None,
    context: ResolutionContext | None,
    deadline: float | None,
) -> ResolutionResult:
    """Look up a label by ordinary resolution.

    Raises:
        ResolutionError: If the lookup failed.
    """
    flow = resolver._resolve_flow
    result = flow.resolve_label(
        label, normalized_domain=domains, context=context, deadline=deadline
    )
    if result.status is ResolutionStatus.NO_MATCH and not flow.is_blocked(label):
        result = (
            _from_iso2(
                resolver, label, domains=domains, context=context, deadline=deadline
            )
            or result
        )
    if result.status is ResolutionStatus.ERROR:
        raise _resolution_error(label, result)
    return result


def _read_label(
    resolver: Resolver, label: str, **scope: Any
) -> tuple[_Identity | None, list[_Identity]]:
    """Return the entity of a label, and the entities that an ambiguous one can mean."""
    result = _resolve_label(resolver, label, **scope)
    if result.is_resolved and result.entity_id is not None:
        return (result.pack_id, result.entity_id), []
    if result.is_ambiguous:
        # The result lists a few of the entities that have the name.
        possible = _named(resolver, label, **scope)
        possible += [
            (hit.pack_id or result.pack_id, hit.entity_id) for hit in result.candidates
        ]
        return None, list(dict.fromkeys(possible))
    return None, []


def _candidate_identity(
    resolver: Resolver, candidate: str, **scope: Any
) -> tuple[_Identity | None, list[_Identity]]:
    """Return what :func:`_read_label` does, for a label or an entity ID.

    Strings containing ``"/"`` are treated as entity IDs, which stand for the entity in
    every pack. A retired ID becomes the ID that replaced it. The search discards an
    ID that no store has or that the caller's filter excludes.
    """
    if "/" not in candidate:
        return _read_label(resolver, candidate, **scope)
    if replacement_of(candidate) is not None:
        entity = resolver._runner.get_entity(candidate)
        candidate = candidate if entity is None else entity.entity_id
    return (None, candidate), []


def _as_text(value: str) -> str:
    """Return the form in which a query and a candidate are compared as texts."""
    composed = unicodedata.normalize("NFC", plain_text(value))
    return straighten_punctuation(composed.casefold())


def _equal_candidate(query: str, candidates: list[str]) -> str | None:
    """Return the candidate, as written, that is the same text as *query*.

    An identical one comes before one in other capitals.

    Raises:
        TypeError: If a candidate is neither text nor a number.
    """
    text = _as_text(query)
    equal = [
        (candidate, label)
        for candidate in candidates
        if (label := coerce_lookup_input(candidate)) is not None
        and _as_text(label) == text
    ]
    if not text or not equal:
        return None
    return next((each for each, label in equal if label == query), equal[0][0])


def _equal_match(
    resolver: Resolver,
    equal: str,
    *,
    needs_entity: bool,
    domains: frozenset[str] | None,
    context: ResolutionContext | None,
    deadline: float | None,
) -> tuple[str, _Identity | None] | None:
    """Return the candidate that the query equals, with its entity if it has one.

    Returns None if the domain and the context leave out all that the candidate names.
    A label that names nothing, such as "Other", has nothing to leave out.

    Warns if the entity was found by correcting the spelling of the candidate.
    """
    effective = resolver._query_preparer.effective_context(context)
    filtered = domains is not None or effective.model_copy(update={"hints": {}}) != (
        ResolutionContext()
    )
    if not needs_entity and not filtered:
        return equal, None
    label = coerce_lookup_input(equal) or ""
    runner = resolver._runner
    if "/" in label and isinstance(runner, MultiPackRunner):
        found = runner.find_id(label, runner.available_packs, deadline=deadline)
        if found:
            query, scope = resolver._query_preparer.prepare_query(
                label, context, domains
            )
            searched = query.domains or runner.available_packs
            kept = runner.retain_in_scope(
                query,
                scope,
                [each for each in found if each[0] in searched],
                deadline=deadline,
            )
            return (equal, kept[0]) if kept else None
    result = _resolve_label(
        resolver, label, domains=domains, context=context, deadline=deadline
    )
    identity = None
    if result.is_resolved and result.entity_id is not None:
        identity = result.pack_id, result.entity_id
    if needs_entity:
        resolver._warn_if_corrected(label, result)
    if filtered and identity is None:
        named = partial(_named, resolver, label, deadline=deadline)
        if named(domains=None, context=ResolutionContext()) and not named(
            domains=domains, context=context
        ):
            return None
    return equal, identity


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

    if sum(map(str.isalpha, query_norm)) < _MIN_SIMILAR_LETTERS:
        return False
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


def _is_named(resolver: Resolver, query: str, hit: CandidateSummary) -> bool:
    """Return whether the query is a code or name of the hit."""
    if is_exact(hit):
        return True
    # The hit may report a weaker tier when another entity shares the name.
    query_norm, names = _query_and_names(resolver, query, hit)
    return query_norm in names


def _names_several(
    resolver: Resolver,
    query: str,
    best: CandidateSummary,
    ranked: list[CandidateSummary],
) -> str | None:
    """Return the text that is a code or name of *best* and of another hit.

    For a spelling correction, it is one of the texts that *best* matched.
    """
    rivals = [
        hit
        for hit in ranked
        if hit.entity_id != best.entity_id
        and (is_exact(hit) or hit.match_tier is best.match_tier)
    ]
    texts = (
        [item.matched_value for item in best.top_evidence if item.matched_value]
        if best.is_spelling_correction
        else [query]
    )
    return next(
        (
            text
            for text in dict.fromkeys(texts if rivals else ())
            if _is_named(resolver, text, best)
            and any(_is_named(resolver, text, hit) for hit in rivals)
        ),
        None,
    )


def _identities(
    resolver: Resolver,
    candidates: list[str],
    *,
    domains: frozenset[str] | None,
    context: ResolutionContext | None,
    deadline: float | None,
) -> dict[_Identity, str | None]:
    """Return each identity with the first candidate that has it, as written.

    An entity that only ambiguous candidates can mean has None. It takes part in the
    decision, so that a text that names it is not given to another candidate.
    """
    written: dict[_Identity, str | None] = {}
    unclear: list[_Identity] = []
    labels: set[str] = set()
    for candidate in candidates:
        label = coerce_lookup_input(candidate)
        if label is None or label in labels:
            continue
        labels.add(label)
        identity, possible = _candidate_identity(
            resolver, label, domains=domains, context=context, deadline=deadline
        )
        if identity is not None:
            written.setdefault(identity, candidate)
        unclear += possible
    clear = {entity_id for _, entity_id in written}
    for identity in unclear:
        if identity[1] not in clear:
            written[identity] = None
    return written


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


class _Reading(NamedTuple):
    """What ``resolve()`` finds for a query, without a limit to the candidates."""

    #: Entities that have the query, or another form of it, as a name or code.
    named: list[CandidateSummary]
    #: The entity that ``resolve()`` returns.
    entity_id: str | None = None
    #: Whether only the date of the context keeps out a record with that name.
    is_out_of_date: bool = False
    #: Entities that the query matches only as a misspelt name.
    corrected: tuple[CandidateSummary, ...] = ()


def _read_as_resolve(
    resolver: Resolver,
    query: str,
    *,
    domain: str | list[str] | None,
    context: ResolutionContext | None,
    deadline: float | None,
) -> _Reading:
    """Read *query* as ``resolve()`` does, which knows other forms of a name.

    "S. Africa" is South Africa there. The search among the candidates reads the text
    only as typed.
    """
    if not isinstance(resolver._runner, MultiPackRunner):
        return _Reading([])
    try:
        decision = decide_among(
            resolver._runner,
            resolver._query_preparer,
            query,
            domain=domain,
            context=context,
            allowed_identities=None,
            deadline=deadline,
        )
    except NormalizationError:
        return _Reading([])
    if decision is None or decision.status is ResolutionStatus.ERROR:
        return _Reading([])
    is_out_of_date = bool(decision._out_of_date)
    corrected = tuple(
        hit
        for hit in decision.candidates
        if hit.is_spelling_correction
        and decision.status is not ResolutionStatus.NO_MATCH
    )
    policy = resolver._match_rules(None, UNSET).get("policy")
    if policy is not None:
        decision = policy.apply(decision, get_entity=resolver._code_lookup.get_entity)
    named = [hit for hit in decision.candidates if is_exact(hit)]
    return _Reading(named, decision.entity_id, is_out_of_date, corrected)


def _is_candidate(
    hit: CandidateSummary, candidates: frozenset[tuple[str | None, str]]
) -> bool:
    return not candidates.isdisjoint(
        {(hit.pack_id, hit.entity_id), (None, hit.entity_id)}
    )


def _with_another_part(
    resolver: Resolver, query: str, ranked: list[CandidateSummary]
) -> frozenset[str]:
    """Return the inexact hits whose name has another number, direction or word.

    Another word counts for the caller's own records. Text search finds only names that
    hold every word typed, so it can only be in a match by similarity.
    """
    has_part = has_number_or_direction(query)
    runner = resolver._runner

    def is_another(hit: CandidateSummary) -> bool:
        may_have_word = (
            hit.match_tier is MatchTier.FUZZY
            and isinstance(runner, MultiPackRunner)
            and hit.pack_id is not None
            and runner._is_own_record(hit.pack_id, hit.entity_id)
        )
        if not has_part and not may_have_word:
            return False
        query_norm, names = _query_and_names(resolver, query, hit)
        return bool(has_part and replaced_part(query_norm, names)) or (
            may_have_word
            and all(
                other_word(with_capital_letters(query_norm, query), name, may_cut=True)
                for name in names
            )
        )

    return frozenset(
        hit.entity_id
        for hit in ranked
        if hit.match_tier is not None and not is_exact(hit) and is_another(hit)
    )


def _is_plausible(
    query_norm: str,
    names: set[str],
    hit: CandidateSummary,
    *,
    unrestricted: list[CandidateSummary],
    candidates: frozenset[tuple[str | None, str]],
    must_resemble: bool,
) -> bool:
    """Judge an inexact hit against the search without the candidate restriction.

    Score reflects rank among the candidates, so a lone candidate scores
    well on one shared word. A query equal to one of the hit's own names passes.
    Any other must not name another entity exactly, and must resemble the hit's
    name or, without *must_resemble*, lead to it in an ordinary search, with a fair
    score if it is misspelt.
    """
    from resolvekit._core.engine.multi_runner import MAX_CANDIDATES_PER_PACK

    # The hit may report a weaker tier when another entity shares the name.
    if query_norm in names:
        return True
    if any(
        is_exact(other) and not _is_candidate(other, candidates)
        for other in unrestricted
    ):
        return False
    if _is_similar(query_norm, names):
        return True
    if must_resemble:
        return False
    same_pack = [other for other in unrestricted if other.pack_id == hit.pack_id]
    preview = same_pack[:MAX_CANDIDATES_PER_PACK]
    return any(
        other.entity_id == hit.entity_id
        and (
            not other.is_spelling_correction
            or (other.score or 0.0) >= _MIN_CORRECTED_LEAD_SCORE
        )
        for other in preview
    )


def _misspells_another(
    resolver: Resolver,
    query: str,
    hit: CandidateSummary,
    corrected: tuple[CandidateSummary, ...],
    candidates: frozenset[tuple[str | None, str]],
) -> bool:
    """Return whether the query is a misspelt name of an entity outside *candidates*.

    It may be a misspelt name of *hit* instead, if that has a name as close to it.
    """
    from rapidfuzz.distance import OSA

    def edits(one: CandidateSummary) -> int:
        query_norm, names = _query_and_names(resolver, query, one)
        return min(
            (OSA.distance(query_norm, name) for name in names), default=sys.maxsize
        )

    others = [one for one in corrected if not _is_candidate(one, candidates)]
    return bool(others) and edits(hit) > min(map(edits, others))


def _word_similarity(query_norm: str, names: set[str]) -> float:
    """Add up how close each word of the query is to a word of the best name."""
    from rapidfuzz import fuzz

    return max(
        (
            sum(
                max(fuzz.ratio(word, other) for other in name.split())
                for word in query_norm.split()
            )
            for name in names
            if name.split()
        ),
        default=0.0,
    )


def _closest_of_equals(
    resolver: Resolver,
    query: str,
    best: CandidateSummary,
    ranked: list[CandidateSummary],
) -> CandidateSummary | None:
    """Return the closest name among the inexact hits that score as *best* does.

    Hits with equal scores come in the order of the catalogue. Returns None if two
    names are equally close.
    """
    equals = {
        hit.entity_id: hit
        for hit in reversed(ranked)
        if hit.match_tier is best.match_tier and hit.score == best.score
    }
    if is_exact(best) or len(equals) < 2:
        return best
    similarity = {
        entity_id: _word_similarity(*_query_and_names(resolver, query, hit))
        for entity_id, hit in equals.items()
    }
    closest, second = sorted(similarity, key=similarity.__getitem__, reverse=True)[:2]
    return None if similarity[closest] == similarity[second] else equals[closest]


def _snap_dispatch(
    *,
    resolver: Resolver,
    query: str | None,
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
        query: The query string to match. None is a missing value.
        candidates: Entity IDs or free-text labels to constrain the match to.
            A candidate that equals the query is the answer. Other labels are
            resolved to entity IDs; unresolvable labels and missing values are
            skipped. A number is read as its text.
        max_distance: How loose the match may be, from 0 to 1. A match needs a
            score of at least ``1 - max_distance``. Up to the default, an inexact match must also pass
            :func:`_is_plausible`.
        to: Output to read from the match. ``None`` returns the candidate.
        domain: Optional domain filter.
        context: Optional resolution context.
        output_spec: Compiled output of a view. It replaces *to*.
        deadline: Monotonic time by which the match must be found.

    Returns:
        The closest matching candidate as the caller wrote it, or its output.
        ``None`` when no candidate is accepted, or when its entity is missing and
        an output was asked for.

    Raises:
        ResolutionError: If the lookup of a candidate label fails or times out, or
            if nothing matches and part of the search failed.
        TimeoutError: If a search passes *deadline*.
    """
    if query is None:
        return None
    check_deadline(deadline)
    as_written = output_spec is None and to is None
    domains = _normalize_domain(domain)
    equal = _equal_candidate(query, candidates)
    if equal is None:
        found = _closest(
            resolver,
            query,
            _identities(
                resolver,
                candidates,
                domains=domains,
                context=context,
                deadline=deadline,
            ),
            max_distance=max_distance,
            domain=domain,
            context=context,
            deadline=deadline,
        )
    else:
        found = _equal_match(
            resolver,
            equal,
            needs_entity=not as_written,
            domains=domains,
            context=context,
            deadline=deadline,
        )
    if found is None:
        return None
    candidate, identity = found
    if as_written:
        return candidate
    if identity is None:
        return None
    pack_id, entity_id = identity
    entity = _entity_for_hit(resolver, entity_id, pack_id)
    if entity is None:
        return None
    return (
        apply_target(entity, to)
        if output_spec is None
        else apply_output(entity, output_spec)
    )


def _written_as(
    written: dict[_Identity, str | None], entity_id: str, pack_id: str | None
) -> tuple[str, _Identity] | None:
    """Return the candidate that stands for an entity, or None if it is ambiguous.

    An ID stands for the entity in every pack, and a label for one pack.
    """
    candidate = next(
        candidate
        for (pack, candidate_id), candidate in written.items()
        if candidate_id == entity_id and pack in (None, pack_id)
    )
    return None if candidate is None else (candidate, (pack_id, entity_id))


def _closest(
    resolver: Resolver,
    query: str,
    written: dict[_Identity, str | None],
    *,
    max_distance: float,
    domain: str | list[str] | None,
    context: ResolutionContext | None,
    deadline: float | None,
) -> tuple[str, _Identity] | None:
    """Return the candidate that the search among *written* accepts, and its entity.

    Warns if it was found by correcting the spelling of *query*.
    """
    if not written:
        return None
    candidate_set = frozenset(written)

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
    checked = max_distance <= _DEFAULT_MAX_DISTANCE
    reading = _Reading([])
    if not any(is_exact(hit) and _is_candidate(hit, candidate_set) for hit in ranked):
        reading = _read_as_resolve(
            resolver, query, domain=domain, context=context, deadline=deadline
        )
        meant = [
            hit
            for hit in reading.named
            if _is_candidate(hit, candidate_set) and (hit.score or 0.0) >= min_score
        ]
        if len(meant) > 1:
            meant = [hit for hit in meant if hit.entity_id == reading.entity_id]
            if not meant:
                return None
        if meant:
            return _written_as(written, meant[0].entity_id, meant[0].pack_id)
        if checked and reading.is_out_of_date:
            ranked = []
    others = _with_another_part(resolver, query, ranked) if checked else frozenset()
    # A name with another number or direction is no rival of the others either.
    rivals = [hit for hit in ranked if hit.entity_id not in others]
    must_resemble = False
    best = None
    unrestricted: list[CandidateSummary] | None = None
    for hit in ranked:
        if not _is_candidate(hit, candidate_set):
            continue
        if (hit.score or 0.0) < min_score:
            continue
        # A backend outside the package may not report a tier.
        if checked and hit.match_tier is not None and not is_exact(hit):
            if hit.entity_id in others:
                # The search may lead to the next candidate only because it shares
                # the number or direction.
                must_resemble = True
                continue
            if hit.is_spelling_correction and _misspells_another(
                resolver, query, hit, reading.corrected, candidate_set
            ):
                continue
            query_norm, names = _query_and_names(resolver, query, hit)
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
                unrestricted += reading.named
            if not _is_plausible(
                query_norm,
                names,
                hit,
                unrestricted=unrestricted,
                candidates=candidate_set,
                must_resemble=must_resemble,
            ):
                continue
        best = _closest_of_equals(resolver, query, hit, rivals)
        break

    if best is None:
        if failed:
            raise _resolution_error(query, failed[0])
        return None
    entity_id, pack_id = best.entity_id, best.pack_id
    shared = _names_several(resolver, query, best, rivals)
    if shared is not None:
        decision = _decide_as_resolve(
            resolver,
            shared,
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

    found = _written_as(written, entity_id, pack_id)
    if (
        found is not None
        and best.is_spelling_correction
        and not _is_named(resolver, query, best)
    ):
        resolver._warn_corrected(query, entity_id)
    return found
