"""The implementation of ``snap()``.

Asks ``resolve()`` which candidate *query* names, first among the candidates and then in
all the data. The list decides only between entities that ``resolve()`` cannot tell apart.

The public surface lives at :func:`resolvekit.snap` (convenience layer)
and :meth:`Resolver.snap`; both delegate here.
"""

from __future__ import annotations

import re
import unicodedata
from functools import partial
from typing import TYPE_CHECKING, Any

from resolvekit._core.api.output_spec import apply_output, apply_target
from resolvekit._core.api.query.context import _normalize_domain
from resolvekit._core.api.search.ranked import decide_among
from resolvekit._core.config import UNSET
from resolvekit._core.engine.multi_runner import MultiPackRunner
from resolvekit._core.engine.tier_utils import is_exact
from resolvekit._core.errors import _resolution_error
from resolvekit._core.linking.exact_code import check_deadline
from resolvekit._core.linking.retired import replacement_of
from resolvekit._core.model import (
    ReasonCode,
    ResolutionContext,
    ResolutionStatus,
)
from resolvekit._core.util.lookup_input import coerce_lookup_input
from resolvekit._core.util.name_forms import plain_text
from resolvekit._core.util.name_words import (
    count_missing_numbers,
    is_part_of_name,
    is_shortened_name,
    other_word,
    replaced_part,
    with_capital_letters,
)
from resolvekit._core.util.normalization import (
    NormalizationError,
    straighten_punctuation,
)

if TYPE_CHECKING:
    from collections.abc import Callable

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

# A whole number that is written with a decimal part of zeros.
_WHOLE_NUMBER = re.compile(r"\A(-?[0-9]+)\.0+\Z")

# The default ``max_distance``. A caller who passes a larger one has asked for
# loose matches, so only the score floor applies.
_DEFAULT_MAX_DISTANCE = 0.5
# How many names to look at for others that hold the text.
_MOST_HOLDERS = 20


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
    resolver: Resolver, label: str, *, as_written: bool, **scope: Any
) -> tuple[_Identity | None, list[_Identity]]:
    """Return the entity of a label, and the entities that an ambiguous one can mean.

    With *as_written*, the answer is the label itself. A label such as "Ministry of
    Commerce" then stands for the only entity that has the name, of whatever country.
    """
    result = _resolve_label(resolver, label, **scope)
    if result.is_resolved and result.entity_id is not None:
        return (result.pack_id, result.entity_id), []
    if as_written and ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY in result.reasons:
        owners = _named(resolver, label, **scope)
        if len(owners) == 1:
            return owners[0], []
    if result.is_ambiguous:
        # The result lists a few of the entities that have the name.
        possible = _named(resolver, label, **scope)
        possible += [
            (hit.pack_id or result.pack_id, hit.entity_id) for hit in result.candidates
        ]
        return None, list(dict.fromkeys(possible))
    return None, []


def _candidate_identity(
    resolver: Resolver, candidate: str, *, as_written: bool, **scope: Any
) -> tuple[_Identity | None, list[_Identity]]:
    """Return what :func:`_read_label` does, for a label or an entity ID.

    Strings containing ``"/"`` are treated as entity IDs, which stand for the entity in
    every pack. A retired ID becomes the ID that replaced it. The search discards an
    ID that no store has or that the caller's filter excludes.
    """
    if "/" not in candidate:
        return _read_label(resolver, candidate, as_written=as_written, **scope)
    if replacement_of(candidate) is not None:
        entity = resolver._runner.get_entity(candidate)
        candidate = candidate if entity is None else entity.entity_id
    return (None, candidate), []


def _as_text(value: str) -> str:
    """Return the form in which a query and a candidate are compared as texts."""
    composed = unicodedata.normalize("NFC", plain_text(value))
    return straighten_punctuation(composed.casefold())


def _as_number(text: str) -> str:
    """Return "3" for "3.0", as pandas writes whole numbers in a column with a gap."""
    return _WHOLE_NUMBER.sub(r"\1", text)


def _equal_candidate(query: str, candidates: list[str]) -> str | None:
    """Return the candidate, as written, that is the same text as *query*.

    An identical one comes before one in other capitals, and that one before "3" for
    "3.0".

    Raises:
        TypeError: If a candidate is neither text nor a number.
    """
    text = _as_text(query)
    equal = [
        (candidate, label)
        for candidate in candidates
        if (label := coerce_lookup_input(candidate)) is not None
        and _as_number(_as_text(label)) == _as_number(text)
    ]
    if not text or not equal:
        return None
    # The closest one, and the first of those that are as close.
    return min(equal, key=lambda item: (item[1] != query, _as_text(item[1]) != text))[0]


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


def _identities(
    resolver: Resolver,
    candidates: list[str],
    *,
    as_written: bool,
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
            resolver,
            label,
            as_written=as_written,
            domains=domains,
            context=context,
            deadline=deadline,
        )
        if identity is not None:
            written.setdefault(identity, candidate)
        unclear += possible
    clear = {entity_id for _, entity_id in written}
    for identity in unclear:
        if identity[1] not in clear:
            written[identity] = None
    return written


def _decide_among_candidates(
    resolver: Resolver,
    query: str,
    *,
    candidates: frozenset[tuple[str | None, str]],
    domain: str | list[str] | None,
    context: ResolutionContext | None,
    deadline: float | None,
) -> ResolutionResult:
    """Return what ``resolve()`` would answer if only the candidates existed."""
    result = decide_among(
        resolver._runner,
        resolver._query_preparer,
        query,
        domain=domain,
        context=context,
        allowed_identities=candidates,
        deadline=deadline,
    )
    assert result is not None  # Every other backend cannot limit its search.
    result = result._unless_undecided()
    if result.status is ResolutionStatus.ERROR:
        raise _resolution_error(query, result)
    policy = resolver._match_rules(None, UNSET).get("policy")
    if policy is None:
        return result
    return policy.apply(result, get_entity=resolver._code_lookup.get_entity)


def _is_candidate(
    hit: ResolutionResult | CandidateSummary, listed: frozenset[_Identity]
) -> bool:
    return hit.entity_id is not None and not listed.isdisjoint(
        {(hit.pack_id, hit.entity_id), (None, hit.entity_id)}
    )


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
        max_distance: How loose the match may be, from 0 to 1. A match needs a score
            of at least ``1 - max_distance``. Above the default, the closest candidate
            is accepted although ``resolve()`` would not answer.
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
                as_written=as_written,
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


def _query_and_names(
    resolver: Resolver, query: str, hit: ResolutionResult | CandidateSummary
) -> tuple[str, set[str]]:
    """Return *query* as the hit's pack normalizes it, and the hit's own names."""
    entity = _entity_for_hit(resolver, hit.entity_id or "", hit.pack_id)
    # Packs normalize the output of the resolver's own normalizer.
    prepared = resolver._normalize(query).normalized
    text = resolver._normalize(prepared, hit.pack_id).normalized
    return text, {name.value_norm for name in entity.names} if entity else set()


def _is_named(resolver: Resolver, query: str, among: ResolutionResult) -> bool:
    """Return whether *query* is a name of the match.

    Text search finds the acronym of a national agency, such as "FIN", which many share.
    """
    if not among.is_resolved:
        return False
    text, names = _query_and_names(resolver, query, among)
    return text in names


def _is_abbreviated(resolver: Resolver, query: str, hit: CandidateSummary) -> bool:
    """Return whether *query* is a name of the caller's own record with words cut off.

    "Univ of Nairobi" and "Univ. of Nairboi" are University of Nairobi. ``resolve()``
    counts the letters that are left out as wrong ones.
    """
    runner = resolver._runner
    if (
        hit.pack_id is None
        or not isinstance(runner, MultiPackRunner)
        or not runner._is_own_record(hit.pack_id, hit.entity_id)
    ):
        return False
    text, names = _query_and_names(resolver, query, hit)
    typed = with_capital_letters(text, query)
    return any(
        _word_count(text) == _word_count(name)
        and not other_word(typed, name, may_cut=True)
        and not count_missing_numbers(text, name)
        and replaced_part(text, [name]) is None
        for name in names
    )


def _word_count(text: str) -> int:
    """Return the number of words in *text*. A mark such as "*" is none."""
    return sum(any(map(str.isalnum, word)) for word in text.split())


def _is_part(resolver: Resolver, query: str, hit: CandidateSummary) -> bool:
    """Return whether a name of the hit has every word of *query*."""
    text, names = _query_and_names(resolver, query, hit)
    return any(is_part_of_name(text, name) for name in names)


def _edits(resolver: Resolver, query: str, hit: CandidateSummary) -> tuple[int, int]:
    """Return how many numbers and letters of *query* are wrong for the hit's name.

    A number tells one record from another, so it comes first. A missing space is no
    wrong letter: "Clinic4" is Clinic 4, and not Clinic.
    """
    from rapidfuzz.distance import OSA

    if is_exact(hit):
        return 0, 0
    text, names = _query_and_names(resolver, query, hit)
    return min(
        (
            (0, 0)
            if is_part_of_name(text, name) or is_shortened_name(text, name)
            else (
                count_missing_numbers(text, name),
                OSA.distance(text.replace(" ", ""), name.replace(" ", "")),
            )
            for name in names
        ),
        default=(0, len(text)),
    )


def _only_listed(
    resolver: Resolver,
    query: str,
    result: ResolutionResult,
    among: ResolutionResult,
    holders: Callable[[], list[CandidateSummary]],
) -> CandidateSummary | None:
    """Return the one candidate among the entities that ``resolve()`` cannot tell apart.

    The list is evidence that the entities outside it are not meant. It is none against
    a name outside it that is closer to a misspelt text, nor for a word that several
    loaded names hold and none is known by.

    Args:
        resolver: The resolver.
        query: The text.
        result: What ``resolve()`` answers.
        among: What it would answer if only the candidates existed.
        holders: Searches all the data for names that hold the text.
    """
    rivals, hits = list(result.candidates), list(among.candidates)
    abbreviated = [hit for hit in hits if _is_abbreviated(resolver, query, hit)]
    if ReasonCode.FILTERED_BY_CONSTRAINT in result.reasons and not result.is_ambiguous:
        return None  # The text names a record that is out of date.
    if result.is_ambiguous and (
        cut := [h for h in abbreviated if _edits(resolver, query, h) == (0, 0)]
    ):
        hits = cut
    elif result.is_ambiguous:
        hits = [h for h in hits if h.entity_id not in among._rejected_ids]
        # "Homa" is part of several names, and is not read as a misspelt "Mombasa".
        tiers = {
            h.match_tier for h in rivals if h.entity_id not in result._rejected_ids
        }
        wrong = {h.entity_id: _edits(resolver, query, h) for h in (*rivals, *hits)}
        hits = [
            hit
            for hit in hits
            if hit.match_tier in tiers and wrong[hit.entity_id] == min(wrong.values())
        ]
    elif abbreviated and not result.is_resolved:
        hits = abbreviated
    elif ReasonCode.PARTIAL_NAME in result.reasons:
        held = {h.entity_id for h in holders() if _is_part(resolver, query, h)}
        hits = [h for h in hits if held == {h.entity_id}]
    else:
        return None
    return hits[0] if len(hits) == 1 else None


def _closest(  # noqa: PLR0911 (one return for each kind of answer)
    resolver: Resolver,
    query: str,
    written: dict[_Identity, str | None],
    *,
    max_distance: float,
    domain: str | list[str] | None,
    context: ResolutionContext | None,
    deadline: float | None,
) -> tuple[str, _Identity] | None:
    """Return the candidate that ``resolve()`` finds for *query*, and its entity.

    A candidate that has the text as its name or code comes first, also if ``resolve()``
    would choose a namesake that is not listed. Of several entities that ``resolve()``
    cannot tell apart, the only one listed is the answer.

    Warns if it was found by correcting the spelling of *query*.
    """
    flow = resolver._resolve_flow
    if not written:
        return None
    listed = frozenset(written)

    def accept(
        hit: ResolutionResult | CandidateSummary | None,
    ) -> tuple[str, _Identity] | None:
        if (
            hit is None
            or hit.entity_id is None
            or (hit.score or 0.0) < 1.0 - max_distance
        ):
            return None
        found = _written_as(written, hit.entity_id, hit.pack_id)
        if found is not None and hit.is_spelling_correction:
            resolver._warn_corrected(query, hit.entity_id)
        return found

    scope: dict[str, Any] = {"context": context, "deadline": deadline}
    if isinstance(resolver._runner, MultiPackRunner):
        domains = _normalize_domain(domain)
        if flow.names_nothing(query, domains):
            return None
        try:
            among = _decide_among_candidates(
                resolver, query, candidates=listed, domain=domain, **scope
            )
        except NormalizationError:
            return None
        needs_country = ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY in among.reasons
        if (is_exact(among) and not needs_country) or _is_named(resolver, query, among):
            return accept(among)
        result = flow.resolve_row(
            query,
            normalized_domain=domains,
            use_capabilities=False,
            closing_marks=True,
            **scope,
            **resolver._match_rules(None, UNSET),
        )
        if result.status is ResolutionStatus.ERROR:
            raise _resolution_error(query, result)
        check_deadline(deadline)
        if is_exact(result):
            # Another form of a name, such as "S. Africa", which only resolve() reads.
            named = {
                hit.entity_id: hit
                for hit in (*result.candidates, *result._unlisted_exact)
                if is_exact(hit) and _is_candidate(hit, listed)
            }
            only = next(iter(named.values())) if len(named) == 1 else None
            hit = named.get(result.entity_id or "", only)
            if hit is not None or max_distance <= _DEFAULT_MAX_DISTANCE:
                return accept(hit)
        elif result.is_resolved and _is_candidate(result, listed):
            return accept(result)
        else:
            holders = partial(
                resolver._search_internal,
                query,
                top_k=_MOST_HOLDERS,
                domain=domain,
                with_records=False,
                **scope,
            )
            only = accept(_only_listed(resolver, query, result, among, holders))
            if only is not None or max_distance <= _DEFAULT_MAX_DISTANCE:
                return only
    # The caller asked for loose matches, or the backend cannot limit its search.
    ranked = [
        hit
        for hit in resolver._search_internal(
            query,
            top_k=len(listed) * max(1, len(resolver._runner.available_packs)),
            domain=domain,
            allowed_identities=listed,
            with_records=False,
            **scope,
        )
        if _is_candidate(hit, listed)
    ]
    # Hits with equal scores come in the order of the catalogue.
    tied = {
        hit.entity_id
        for hit in ranked
        if (hit.score, hit.match_tier) == (ranked[0].score, ranked[0].match_tier)
    }
    return accept(ranked[0]) if len(tied) == 1 else None
