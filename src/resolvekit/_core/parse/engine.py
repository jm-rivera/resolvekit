"""Parse engine: find mentions, link them, settle overlaps, build entities.

``parse_documents`` serves ``Resolver.parse()`` and ``Resolver.parse_bulk()``. It
takes each document through ``detect``, ``link_documents`` and ``_assemble``. An
evaluation calls the first two for all its cases at once, so that their questions to
custom capabilities share batches.

Cost model
----------
Each span of a document is one search of the index of names.

One type lookup per pack covers the document. Same-typed spans share
a prepared context and repeated surfaces can reuse cached decisions.
When ``to=`` is set, the pivot hydrates unique resolved identities by pack.

Use one Resolver per worker thread.

Overlap arbitration is a greedy sweep, ``O(m log m)``.
"""

from __future__ import annotations

import re
import sqlite3
import time
import warnings
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from functools import cache, cached_property, partial
from itertools import accumulate, pairwise, repeat
from pathlib import Path
from typing import TYPE_CHECKING

from resolvekit._core.errors_base import ResolvekitWarning
from resolvekit._core.linking.containment import COUNTRY_TYPE
from resolvekit._core.matching.words import FUNCTION_WORDS
from resolvekit._core.util.iso_codes import iso2_to_iso3

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator

    from resolvekit._core.model.capability_answers import MentionScope, RowAnswers
    from resolvekit._core.model.query import ResolutionContext
    from resolvekit._core.model.result import ReasonCode, ResolutionResult
    from resolvekit._core.parse.automaton import _RawHit
    from resolvekit._core.parse.codes import PackCodes
    from resolvekit._core.parse.detect import _LinkedSpan
    from resolvekit._core.parse.link import MentionCapabilities, ParseBackend
    from resolvekit._core.parse.result import DroppedSpan, ParsedEntity
    from resolvekit._core.registry import ParsePolicy
    from resolvekit._core.store import EntityStore

_PACKAGE = str(Path(__file__).parents[2])

# The text between a country and the name of its ministry: "Kenya's Ministry". A comma
# or a new line can begin another part of the text, so neither counts.
_BEFORE_NAME = re.compile(r"(?:['\u2019]s?)?[^\S\r\n]+")
# The text between a ministry and its country: "Ministry of Health of the Gambia".
_AFTER_NAME = re.compile(
    r"[^\S\r\n]*\(|[^\S\r\n]+(?:(?:of|de|del|du|des)[^\S\r\n]+(?:(?:the|la|el|los)[^\S\r\n]+|l['\u2019])?|d['\u2019])",
    re.IGNORECASE,
)
# The bodies that many states have, and what one is for: "Department of Commerce".
_UNITS = frozenset({"department", "ministry", "office", "bureau"})
_TOPIC = re.compile(r"[^\S\r\n]+of[^\S\r\n]+(?:the[^\S\r\n]+)?(?=[A-Z])")
# What stands between a place and the area that it is in: "Milano (MI)".
_BEFORE_AREA = re.compile(r",[^\S\r\n]*|[^\S\r\n]*\([^\S\r\n]*")
# What a sentence can have before a place, in the languages of ``ordinary_words.json``.
_BEFORE_PLACE = FUNCTION_WORDS | {
    *("about", "above", "across", "along", "around", "behind", "below"),
    *("beyond", "from", "inside", "into", "near", "off"),
    *("outside", "over", "past", "since", "through", "to"),
    *("toward", "towards", "under", "until", "via", "within"),
    *("dans", "depuis", "vers", "près", "chez"),
    *("sous", "sur", "entre", "avant", "après"),
    *("desde", "hacia", "hasta", "cerca", "sobre", "tras", "según"),
    *("aus", "bei", "nach", "nahe", "über"),
    *("unter", "vor", "hinter", "zwischen", "seit"),
    *("em", "perto", "até"),
    *("dal", "nel", "nella", "verso", "presso", "fra", "tra"),
}
# The word or number before the last word of a name, as in "High Street, Somerset".
_IN_LONGER_NAME = re.compile(r"(\b[A-Z][\w'\u2019-]*|\d)[^\S\r\n]+$")


@dataclass(frozen=True)
class ParseScope:
    """What a document may mention. The documents of one call share it.

    Attributes:
        packs: The packs to detect over, in order.
        context: The caller's hints and filters.
        min_score: The caller's minimum score, or None for any.
    """

    packs: list[str]
    context: ResolutionContext | None
    min_score: float | None

    @cached_property
    def day(self) -> date:
        """The date of the documents: ``as_of``, or today."""
        as_of = self.context.as_of if self.context else None
        return as_of or date.today()

    @cached_property
    def for_capabilities(self) -> MentionScope:
        from resolvekit._core.model.capability_answers import MentionScope
        from resolvekit._core.model.query import ResolutionContext

        return MentionScope(frozenset(self.packs), self.context or ResolutionContext())


@dataclass(frozen=True, slots=True)
class ParseCall:
    """What the documents of one call share.

    Attributes:
        backend: The resolver, as a ``ParseBackend``.
        capabilities: The resolver's custom capabilities, if any.
        include_nil: Whether an unlinked mention is reported as an entity.
        correct_spelling: Whether misspelt names are linked too.
        deadline: Monotonic time at which the call runs out of time.
        failures: Collects the failures of each pack.
        contexts: Prepared contexts, shared by mentions with the same scope.
        codes: The codes of each pack that the texts have.
    """

    backend: ParseBackend
    capabilities: MentionCapabilities | None = None
    include_nil: bool = False
    correct_spelling: bool = False
    deadline: float | None = None
    failures: list[tuple[str, tuple[ReasonCode, ...]]] = field(default_factory=list)
    contexts: dict = field(default_factory=dict)
    codes: dict[str, PackCodes] = field(default_factory=dict)

    def is_late(self) -> bool:
        """Whether the call has run out of time."""
        return self.deadline is not None and time.monotonic() >= self.deadline

    def expired(self, pack_id: str = "parse") -> bool:
        """Check between units of work, keeping completed results intact."""
        if not self.is_late():
            return False
        self.timed_out(pack_id)
        return True

    def timed_out(self, pack_id: str = "parse") -> None:
        from resolvekit._core.model.result import ReasonCode

        self.failures.append((pack_id, (ReasonCode.TIMEOUT,)))


@dataclass(slots=True)
class _Mention:
    """A detected name that passed the gates.

    Attributes:
        hit: The detected name.
        context: The filters that detection gave it.
        scope: The scope of its document.
        outcome: What the document reports. It is a failed lookup until the
            mention is matched.
        corrected_to: The entities that a misspelt or unaccented name stands for,
            or None for a stored name. A link to any other entity is not reported.
        answers: The last answers of the custom capabilities.
        result: The decision before the caller's ``min_score``.
    """

    hit: _RawHit
    context: ResolutionContext
    scope: ParseScope
    outcome: _LinkedSpan | DroppedSpan
    corrected_to: Collection[str] | None = None
    answers: RowAnswers | None = None
    result: ResolutionResult | None = None


@dataclass(slots=True)
class Document:
    """One text on its way through the engine.

    Attributes:
        raw: The text.
        scope: What it may mention.
        row_idx: Its position in a column, or None for a single text.
        spans: What was detected, in detection order.
        exact_hits: Every stored name found, if misspelt names are wanted too.
        unaccented: The names typed without their accents that each pack found,
            with the types of their owners. They may overlap.
        addresses: The offsets of the web and file addresses and of the currency signs
            with letters, which hold no names.
    """

    raw: str
    scope: ParseScope
    row_idx: int | None = None
    spans: list[_Mention | DroppedSpan] = field(default_factory=list)
    exact_hits: list[_RawHit] = field(default_factory=list)
    unaccented: dict[str, list[tuple[_RawHit, frozenset[str]]]] = field(
        default_factory=dict
    )
    addresses: list[tuple[int, int]] = field(default_factory=list)

    @property
    def mentions(self) -> list[_Mention]:
        return [span for span in self.spans if isinstance(span, _Mention)]

    @property
    def linked(self) -> list[_LinkedSpan]:
        from resolvekit._core.parse.detect import _LinkedSpan

        return [
            mention.outcome
            for mention in self.mentions
            if isinstance(mention.outcome, _LinkedSpan)
        ]


def parse_documents(
    values: Sequence[str],
    *,
    scope: ParseScope,
    call: ParseCall,
    tag_rows: bool,
) -> tuple[list[ParsedEntity], list[DroppedSpan]]:
    """Parse one or more documents, tagging row indices only for a column.

    Without capabilities each document is finished before the next one starts, so that a
    timeout leaves the earlier ones complete. With capabilities
    every document is read before they are asked, so that a text in many documents
    is sent once.

    Args:
        values: Sequence of raw text values (one per row).
        scope: What the documents may mention.
        call: The resolver and the options of the call.
        tag_rows: Preserve source positions for column input.

    Returns:
        ``(entities, dropped_spans)`` with all rows concatenated. The entities of
        a row are sorted by start offset, and its dropped spans are in detection
        order. Each entity carries its ``row_idx`` for identification.
    """
    documents: list[Document] = []
    for index, raw in enumerate(values):
        if call.expired():
            break
        document = detect(raw, scope, call, row_idx=index if tag_rows else None)
        documents.append(document)
        if call.capabilities is None:
            link_documents([document], call)
    if call.capabilities is not None:
        link_documents(documents, call)

    parsed = [_assemble(document) for document in documents]
    _warn_lost(dropped for _, dropped in parsed)
    return (
        [entity for entities, _ in parsed for entity in entities],
        [span for _, dropped in parsed for span in dropped],
    )


# Detection


def detect(
    raw: str, scope: ParseScope, call: ParseCall, *, row_idx: int | None = None
) -> Document:
    """Find the names in a text, and gate the stored ones that do not overlap.

    The longest stored name at each offset comes first. ``_link_unaccented`` settles
    the names typed without their accents against the stored ones.
    """
    from resolvekit._core.model.result import ReasonCode
    from resolvekit._core.parse.addresses import address_spans, outside_addresses
    from resolvekit._core.parse.automaton import (
        build_or_get_automaton,
        hide_nested,
        without_ended_lists,
    )
    from resolvekit._core.parse.codes import PackCodes, read_codes
    from resolvekit._core.parse.link import dropped_span
    from resolvekit._core.parse.readings import SourceText

    document = Document(raw or "", scope, row_idx)
    if not document.raw.strip():
        return document
    # Its readings are the same for all packs.
    source = SourceText(raw)
    document.addresses = address_spans(raw)
    backend = call.backend
    all_phrases: list[_RawHit] = []
    for pack_id in scope.packs:
        if call.expired(pack_id):
            break
        entity_types_hint = scope.context._types_in(pack_id) if scope.context else None
        try:
            store = backend._runner.store_for_domain(pack_id)
        except ValueError:  # The pack has no store.
            call.failures.append((pack_id, (ReasonCode.STORE_ERROR,)))
            continue

        policy = backend._parse_policy_for(pack_id)
        small_prefixes = (
            policy.index_prefixes(entity_types_hint) if policy.index_prefixes else None
        )
        if small_prefixes is not None and not small_prefixes:
            # Stores treat falsey filters as unrestricted.
            continue
        automaton = build_or_get_automaton(
            store=store,
            profile=policy.profile,
            pack_id=pack_id,
            small_or_full="small" if small_prefixes is not None else "full",
            small_prefixes=small_prefixes,
            data_version_summary=backend._summary_data_version() or "",
            country_types=policy.country_types,
        )
        if call.expired(pack_id):
            break
        hits = outside_addresses(
            automaton.find(source, overlapping=True, expired=call.is_late),
            document.addresses,
        )
        hits = source.without_cut_names(hits)
        try:
            if pack_id not in call.codes:
                call.codes[pack_id] = PackCodes(store, policy, pack_id)
            hits = read_codes(
                source, hits, call.codes[pack_id], addresses=document.addresses
            )
        except (OSError, sqlite3.Error):
            call.failures.append((pack_id, (ReasonCode.STORE_ERROR,)))
        forms = automaton.find_forms(source, hits)
        if forms:
            forms = outside_addresses(forms, document.addresses)
            hits += source.without_cut_names(forms)
            hits.sort(key=lambda hit: (hit.start, -hit.end))
        if not hits:
            continue
        if call.correct_spelling:
            document.exact_hits.extend(hit for hit in hits if not hit.folded)
        phrases = [hit for hit in hits if hit.is_phrase]
        all_phrases += phrases
        # A document can repeat the same surface thousands of times. Read
        # only the type column, once per distinct ID in this pack.
        types = None
        if not call.expired(pack_id):
            try:
                types = store.entity_types_by_id(
                    {eid for hit in hits for eid in hit.entity_ids}
                )
            except (OSError, sqlite3.Error):
                call.failures.append((pack_id, (ReasonCode.STORE_ERROR,)))
        if types is None:
            document.spans += [
                dropped_span(hit, "lookup_failed")
                for hit in _stored_names(hits)
                if not hit.is_phrase
            ]
            continue
        hits = [
            _with_one_meaning(hit, types, policy, entity_types_hint) for hit in hits
        ]
        if entity_types_hint:
            allowed = _with_compatible(entity_types_hint, policy)
            types = {eid: kind for eid, kind in types.items() if kind in allowed}
            eligible = []
            excluded = []
            for hit in hits:
                owners = [eid for eid in hit.entity_ids if eid in types]
                if owners:
                    code = hit.code_shaped or (
                        hit.noncode_owners is not None
                        and hit.noncode_owners.isdisjoint(owners)
                    )
                    eligible.append(hit._replace(entity_ids=owners, code_shaped=code))
                else:
                    excluded.append(hit)
            hits = hide_nested(eligible, excluded)
        elif phrases:
            hits = hide_nested([hit for hit in hits if not hit.is_phrase], phrases)
        try:
            hits = without_ended_lists(
                hits, cache(partial(_have_ended, store, scope.day))
            )
        except (OSError, sqlite3.Error):
            call.failures.append((pack_id, (ReasonCode.STORE_ERROR,)))

        def kinds(hit: _RawHit, types: dict[str, str] = types) -> frozenset[str]:
            return frozenset(types[eid] for eid in hit.entity_ids if eid in types)

        for hit in _stored_names(hits):
            document.spans.append(_gate(document, hit, policy, kinds(hit), call))
        document.unaccented[pack_id] = [(h, kinds(h)) for h in hits if h.folded]
    _hide_in_phrases(document, all_phrases)
    _share_names(document, call)
    return document


def _hide_in_phrases(document: Document, phrases: list[_RawHit]) -> None:
    """Drop the names that start inside a phrase that any pack found.

    "BIS" in "GUINEA-BIS." is the name of a bank in ``org``, and part of the name of a
    country in ``geo``.
    """
    if not phrases:
        return
    phrases = sorted(phrases, key=lambda phrase: phrase.start)
    starts = [phrase.start for phrase in phrases]
    ends = [*accumulate((phrase.end for phrase in phrases), max)]

    def is_inside(start: int, end: int) -> bool:
        before = bisect_left(starts, start)
        return before > 0 and end <= ends[before - 1]

    document.spans = [
        span
        for span in document.spans
        if not is_inside(_place(span).start, _place(span).end)
    ]
    for pack_id, found in document.unaccented.items():
        document.unaccented[pack_id] = [
            (hit, types) for hit, types in found if not is_inside(hit.start, hit.end)
        ]


def _with_one_meaning(
    hit: _RawHit,
    types: dict[str, str],
    policy: ParsePolicy,
    wanted: frozenset[str] | None,
) -> _RawHit:
    """Return an abbreviated name with the owners that it can mean.

    A country goes before a region: "S. Africa" is South Africa and not Southern
    Africa. With one owner left, the name is looked up as it is stored. Otherwise the
    match is ambiguous, as in resolve().
    """
    if not hit.stands_for:
        return hit
    allowed = _with_compatible(wanted, policy) if wanted else frozenset(types.values())
    owners = [eid for eid in hit.entity_ids if types.get(eid) in allowed]
    first = [eid for eid in owners if types[eid] in policy.spelling_types]
    if first and all(
        types[eid] in policy.spelling_types | policy.spelling_rivals for eid in owners
    ):
        owners = first
    if len(set(owners)) != 1:
        return hit
    return hit._replace(
        entity_ids=owners,
        lookup_text=min(name for name, owner in hit.stands_for if owner == owners[0]),
    )


def _have_ended(store: EntityStore, day: date, entity_ids: tuple[str, ...]) -> bool:
    """Tell whether none of the entities exists on *day*."""
    entities = store.bulk_get_entities(list(entity_ids))
    return all(
        (entity.valid_from is not None and day < entity.valid_from)
        or (entity.valid_until is not None and day >= entity.valid_until)
        for entity in entities.values()
    )


def _share_names(document: Document, call: ParseCall) -> None:
    """Let the packs that found the same name decide it together, as resolve() does."""
    from resolvekit._core.parse.link import shared_context

    places: dict[tuple[int, int], list[_Mention]] = {}
    for mention in document.mentions:
        places.setdefault((mention.hit.start, mention.hit.end), []).append(mention)
    for mentions in places.values():
        if len(mentions) > 1:
            context = shared_context([m.context for m in mentions], call.contexts)
            for mention in mentions:
                mention.context = context


def _stored_names(hits: Iterable[_RawHit]) -> Iterator[_RawHit]:
    """Yield the stored names that do not overlap, longest first at each offset.

    A leading "the" does not count, so that "the Caribbean" gives way to the longer
    "Caribbean Community" and not to "Caribbean".
    """
    from resolvekit._core.parse.detect import start_after_article

    def order(hit: _RawHit) -> tuple[int, int, int]:
        return start_after_article(hit), -hit.end, hit.start

    end = 0
    for hit in sorted(hits, key=order):
        if not hit.folded and hit.start >= end:
            yield hit
            end = hit.end


def _find_misspelt(document: Document, pack_id: str, call: ParseCall) -> list[_Mention]:
    """Find and gate misspelt names of one pack between the exact mentions.

    ``resolve()`` judges each one again, under the caller's context and
    threshold. A correction stands only when it leads to the same entity.
    """
    from resolvekit._core.parse.addresses import outside_addresses
    from resolvekit._core.parse.automaton import _RawHit
    from resolvekit._core.parse.link import names_an_entity
    from resolvekit._core.parse.readings import SourceText
    from resolvekit._core.parse.spelling import build_or_get_index

    backend, context = call.backend, document.scope.context
    policy = backend._parse_policy_for(pack_id)
    types = policy.spelling_types
    asked = context._types_in(pack_id) if context is not None else None
    if types and asked:
        types &= _with_compatible(asked, policy)
    if not types or not document.raw.strip() or call.expired(pack_id):
        return []
    try:
        store = backend._runner.store_for_domain(pack_id)
    except ValueError:  # The pack has no store, which detect() has recorded.
        return []
    # A fault here is raised, as for the exact names, because no span could tell.
    index = build_or_get_index(
        store=store,
        profile=policy.profile,
        pack_id=pack_id,
        entity_types=types,
        rival_types=policy.spelling_rivals,
        data_version_summary=backend._summary_data_version() or "",
    )
    taken = {(span.start, span.end) for span in document.linked}
    taken |= {
        (hit.start, hit.end) for hit in document.exact_hits if names_an_entity(hit)
    }
    found = []
    corrections = [
        _RawHit(
            start=item.start,
            end=item.end,
            surface=item.surface,
            entity_ids=[item.entity_id],
            pack_id=pack_id,
        )
        for item in index.find(document.raw, taken=taken)
    ]
    corrections = outside_addresses(corrections, document.addresses)
    corrections = SourceText(document.raw).without_cut_names(corrections)
    for hit in corrections:
        found.append(
            _gate(document, hit, policy, types, call, corrected_to=hit.entity_ids)
        )
    document.spans += found
    return [span for span in found if isinstance(span, _Mention)]


def _gate(
    document: Document,
    hit: _RawHit,
    policy: ParsePolicy,
    entity_types: frozenset[str],
    call: ParseCall,
    *,
    corrected_to: Collection[str] | None = None,
) -> _Mention | DroppedSpan:
    """Return a hit as a mention of its document, unless a gate rejects it."""
    from resolvekit._core.parse.link import dropped_span, gate_span
    from resolvekit._core.parse.result import DroppedSpan

    if hit.is_word and call.capabilities is None:
        return dropped_span(hit, "deny_list")
    gated = gate_span(
        hit,
        backend=call.backend,
        base_context=document.scope.context,
        ctx_cache=call.contexts,
        policy=policy,
        entity_types=entity_types,
        ask_blocked=call.capabilities is not None and call.capabilities.overrides,
    )
    if isinstance(gated, DroppedSpan):
        return gated
    return _Mention(
        hit,
        gated,
        document.scope,
        dropped_span(hit, "lookup_failed"),
        corrected_to,
    )


def _with_compatible(
    entity_types: Collection[str], policy: ParsePolicy
) -> frozenset[str]:
    if not policy.compatible_types:
        return frozenset(entity_types)
    return frozenset(entity_types).union(*map(policy.compatible_types, entity_types))


# Linking


def link_documents(documents: Sequence[Document], call: ParseCall) -> None:
    """Link the mentions of all documents, one step after the other.

    search() comes last, so that it is asked once every document has the
    links it can have without them.
    """
    _link_found(documents, call)
    if call.correct_spelling:
        for pack_id in dict.fromkeys(p for doc in documents for p in doc.scope.packs):
            _link(
                [
                    mention
                    for doc in documents
                    if pack_id in doc.scope.packs
                    for mention in _find_misspelt(doc, pack_id, call)
                ],
                call,
            )
    if call.capabilities is not None:
        _suggest([m for doc in documents for m in _open_mentions(doc)], call)
        _rerank([m for doc in documents for m in _rankable_mentions(doc)], call)


def _link_found(documents: Sequence[Document], call: ParseCall) -> None:
    """Link the detected names that have not been looked up yet."""
    _link([m for doc in documents for m in doc.mentions if m.result is None], call)
    _link_unaccented(documents, call)
    for document in documents:
        document.unaccented.clear()
        _link_beside_country(document, call)
        _drop_longer_names(document)
        _link_beside_area(document, call)


def _match(text: str, context: ResolutionContext, call: ParseCall) -> ResolutionResult:
    """Match one text with the built-in matching.

    Raises:
        TimeoutError: If time runs out.
    """
    if call.capabilities is None:
        return call.backend._resolve_one(text, context=context, deadline=call.deadline)
    return call.capabilities.match(text, context=context)


def _link_beside_country(document: Document, call: ParseCall) -> None:
    """Link the names that need a country, where the text gives it beside them.

    "Department of Commerce" is such a name, and "the U.S. Department of Commerce" and
    "the Department of Commerce of the United States" give the country.
    """
    from resolvekit._core.model.result import ReasonCode

    waiting = [
        mention
        for mention in document.mentions
        if mention.result is not None
        and ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY in mention.result.reasons
        and not mention.context.parent_ids
    ]
    if not waiting:
        return
    raw = document.raw
    # The countries by where the name of a ministry can start after them, and by where
    # they start.
    before: defaultdict[int, set[str]] = defaultdict(set)
    after: defaultdict[int, set[str]] = defaultdict(set)
    for span in document.linked:
        if span.entity_id is not None and span.entity_type == COUNTRY_TYPE:
            after[span.start].add(span.entity_id)
            if gap := _BEFORE_NAME.match(raw, span.end):
                before[gap.end()].add(span.entity_id)
    for mention in waiting:
        hit = mention.hit
        beside = set(before.get(hit.start, ()))
        if gap := _AFTER_NAME.match(raw, hit.end):
            # The gap can hold the start of "the Gambia".
            for start in after.keys() & range(hit.end, gap.end() + 1):
                if _AFTER_NAME.fullmatch(raw, hit.end, start):
                    beside |= after[start]
        if len(beside) != 1:
            continue
        if call.expired(hit.pack_id):
            return
        context = mention.context.model_copy(update={"parent_ids": tuple(beside)})
        try:
            result = _match(hit.lookup_text or hit.surface, context, call)
        except TimeoutError:
            call.timed_out()
            return
        if not result.is_resolved or result.entity_id is None:
            continue
        # A body of no country can have the name too, or a longer one.
        entity = call.backend._runner.get_entity(result.entity_id)
        countries_of = (
            {each.target_id for each in entity.relations} if entity else set()
        )
        if entity and entity.country_code:
            countries_of.add(f"country/{iso2_to_iso3(entity.country_code[:2])}")
        if beside & countries_of:
            _decide(mention, result, call, built_in=True)


def _drop_longer_names(document: Document) -> None:
    """Drop a name that the text goes on with, as in "State Department of Commerce".

    That is the department of a state, and not the "State Department". A country can
    follow the whole name: "Foreign Ministry of Kenya".
    """
    from resolvekit._core.parse.detect import _LinkedSpan
    from resolvekit._core.parse.link import dropped_span

    countries = {
        span.start for span in document.linked if span.entity_type == COUNTRY_TYPE
    }
    for mention in document.mentions:
        hit, outcome = mention.hit, mention.outcome
        if (
            isinstance(outcome, _LinkedSpan)
            and _has_shipped_match(mention)
            and hit.surface.split()[-1].casefold() in _UNITS
            and (topic := _TOPIC.match(document.raw, hit.end))
            and countries.isdisjoint(range(hit.end, topic.end() + 1))
        ):
            mention.outcome = dropped_span(hit, "deny_list")


def _link_beside_area(document: Document, call: ParseCall) -> None:
    """Read a place and the area behind it together, as resolve() does.

    "QC" in "Montréal, QC" is Quebec, and Quezon City elsewhere. The mention of an area is
    dropped if the data does not have the place in it. "House" in "House, New
    Mexico" is a town, and a word in "House No. 7".
    """
    from resolvekit._core.parse.link import dropped_span
    from resolvekit._core.parse.result import DroppedSpan

    def is_place(mention: _Mention, result: ResolutionResult | None) -> bool:
        types = call.backend._parse_policy_for(mention.hit.pack_id).place_types
        return bool(
            result and result.candidates and result.candidates[0].entity_type in types
        )

    mentions = sorted(document.mentions, key=lambda mention: mention.hit.start)
    for place, area in pairwise(mentions):
        if not (
            is_place(place, place.result)
            and _has_shipped_match(place)
            and _has_shipped_match(area)
        ):
            continue
        gap = document.raw[place.hit.end : area.hit.start]
        if not _BEFORE_AREA.fullmatch(gap) or isinstance(area.outcome, DroppedSpan):
            continue
        is_dropped = isinstance(place.outcome, DroppedSpan)
        is_short = is_place(area, area.result) and _is_area_code(area.hit.surface)
        if not (is_short or is_dropped) or (
            is_dropped and _is_in_longer_name(document.raw, place.hit.start)
        ):
            continue
        if call.expired(place.hit.pack_id):
            return
        name, area_id = place.hit.surface, area.outcome.entity_id
        try:
            result = _match(f"{name}, {area.hit.surface}", place.context, call)
            if not result.is_resolved or not is_place(place, result):
                continue
            is_inside = False
            if is_short and area_id:
                within = place.context.model_copy(update={"parent_ids": (area_id,)})
                is_inside = _match(name, within, call).entity_id == result.entity_id
        except TimeoutError:
            call.timed_out()
            return
        _decide(place, result, call)
        if is_short and not is_inside:
            area.outcome = dropped_span(area.hit, "deny_list")


def _is_in_longer_name(text: str, start: int) -> bool:
    """Whether the word at *start* goes on a name or a number, as in "High Street".

    "In" and "From" have a capital only because a sentence starts there.
    """
    before = _IN_LONGER_NAME.search(text, max(0, start - 50), start)
    return before is not None and before[1].casefold() not in _BEFORE_PLACE


def _has_shipped_match(mention: _Mention) -> bool:
    """Whether neither the caller's records nor a custom capability gave the match."""
    return (mention.answers is None or mention.answers.decide_nothing) and not (
        mention.result and mention.result._names_own_record
    )


def _is_area_code(text: str) -> bool:
    return len(text) in (2, 3) and text.isalpha() and text.isupper()


def _link(mentions: list[_Mention], call: ParseCall) -> None:
    """Match each mention, and combine the match with any exact answers."""
    try:
        for mention, answers in zip(
            mentions, _ask(mentions, call, exact=True), strict=True
        ):
            if call.expired(mention.hit.pack_id):
                return
            text, context = mention.hit.surface, mention.context
            if mention.hit.lookup_text is not None:
                # Only the punctuation or an "&" for "and" differs.
                text = mention.hit.lookup_text
            result = _match(text, context, call)
            _decide(mention, result, call, built_in=True)
            _combine(mention, answers, call)
    except TimeoutError:
        call.timed_out()


@dataclass(slots=True)
class _Unaccented:
    """The names that one pack found without their accents in one document.

    Attributes:
        document: The document.
        stored: Its spans for the stored names of the pack, in text order.
        waiting: The names still to be tried, with the types of their owners, in
            text order, longest first at each offset.
        tried: The names tried, as mentions or as gated spans.
        confirmed: The tried mentions that led to an owner, in text order.
    """

    document: Document
    stored: list[_Mention | DroppedSpan]
    waiting: list[tuple[_RawHit, frozenset[str]]]
    tried: list[_Mention | DroppedSpan] = field(default_factory=list)
    confirmed: list[_Mention] = field(default_factory=list)


def _link_unaccented(documents: Sequence[Document], call: ParseCall) -> None:
    """Link the names typed without their accents, once the stored names are settled.

    A confirmed one replaces the stored names that are only a part of it, and rules
    out every later one that overlaps it. The stored names stay when it is not
    confirmed. Each round tries the names that no waiting name before them overlaps,
    so the order of the text decides, and the capabilities get every text of a round
    together.
    """
    from resolvekit._core.parse.result import DroppedSpan

    groups = []
    for document in documents:
        for pack_id, found in document.unaccented.items():
            stored = [s for s in document.spans if _place(s).pack_id == pack_id]
            waiting = [
                (hit, kinds)
                for hit, kinds in found
                if not any(
                    _keeps_its_place(stored[i], hit) for i in _overlapping(stored, hit)
                )
            ]
            if waiting:
                groups.append(_Unaccented(document, stored, waiting))

    while any(group.waiting for group in groups) and not call.expired():
        turns = [(group, _take_turn(group, call)) for group in groups]
        _link([mention for _, mentions in turns for mention in mentions], call)
        for group, mentions in turns:
            group.confirmed += [
                m for m in mentions if not isinstance(m.outcome, DroppedSpan)
            ]
            group.confirmed.sort(key=lambda mention: mention.hit.start)
            group.waiting = [
                name
                for name in group.waiting
                if not _overlapping(group.confirmed, name[0])
            ]

    for group in groups:
        replaced = {
            id(group.stored[i])
            for mention in group.confirmed
            for i in _overlapping(group.stored, mention.hit)
        }
        kept = [span for span in group.document.spans if id(span) not in replaced]
        # Capabilities are not asked again about a name that was not confirmed.
        spans = kept + [
            span.outcome
            if isinstance(span, _Mention) and isinstance(span.outcome, DroppedSpan)
            else span
            for span in group.tried
        ]
        packs = group.document.scope.packs
        spans.sort(key=lambda s: (packs.index(_place(s).pack_id), _place(s).start))
        group.document.spans = spans


def _take_turn(group: _Unaccented, call: ParseCall) -> list[_Mention]:
    """Gate the waiting names that no waiting name before them overlaps."""
    turn: list[_Mention] = []
    waiting = []
    reach = 0
    for hit, kinds in group.waiting:
        if hit.start < reach:
            waiting.append((hit, kinds))
        else:
            policy = call.backend._parse_policy_for(hit.pack_id)
            gated = _gate(
                group.document, hit, policy, kinds, call, corrected_to=hit.entity_ids
            )
            group.tried.append(gated)
            if isinstance(gated, _Mention):
                turn.append(gated)
        reach = max(reach, hit.end)
    group.waiting = waiting
    return turn


def _place(span: _Mention | DroppedSpan) -> _RawHit | DroppedSpan:
    return span.hit if isinstance(span, _Mention) else span


def _overlapping(spans: Sequence[_Mention | DroppedSpan], hit: _RawHit) -> range:
    """Return the positions of the spans that overlap *hit*.

    *spans* are in text order and do not overlap each other.
    """
    return range(
        bisect_right(spans, hit.start, key=lambda span: _place(span).end),
        bisect_left(spans, hit.end, key=lambda span: _place(span).start),
    )


def _keeps_its_place(stored: _Mention | DroppedSpan, unaccented: _RawHit) -> bool:
    """Whether a stored name stands against an unaccented one that overlaps it.

    A stored name that was dropped or found no match still claims the words
    inside it.
    """
    from resolvekit._core.model.result import ResolutionStatus
    from resolvekit._core.parse.detect import _LinkedSpan, stored_name_wins

    place = _place(stored)
    if place.start <= unaccented.start and unaccented.end <= place.end:
        return True
    outcome = stored.outcome if isinstance(stored, _Mention) else stored
    return (
        isinstance(outcome, _LinkedSpan)
        and outcome.status is not ResolutionStatus.NO_MATCH
        and stored_name_wins(outcome, unaccented)
    )


def _suggest(mentions: list[_Mention], call: ParseCall) -> None:
    """Combine what the open mentions have with the answers of search()."""
    from resolvekit._core.parse.link import dropped_span

    done = 0
    try:
        for mention, answers in zip(
            mentions, _ask(mentions, call, exact=False), strict=True
        ):
            # An empty reply that came too late is a timeout too.
            if call.expired(mention.hit.pack_id):
                break
            # Ignore suggestions below the caller's threshold.
            floor = mention.scope.min_score or 0.0
            kept = tuple(a for a in answers.answers if (a.score or 0.0) >= floor)
            if kept or answers.failed is not None or answers.set_aside is not None:
                _combine(mention, replace(answers, answers=kept), call, keep_link=True)
            done += 1
    except TimeoutError:
        call.timed_out()
    # Time ran out for the rest. Their links stand, and a mention without one is
    # undecided.
    for mention in mentions[done:]:
        if not _is_settled(mention):
            mention.outcome = dropped_span(mention.hit, "lookup_failed")


def _rerank(mentions: list[tuple[_Mention, ResolutionResult]], call: ParseCall) -> None:
    """Ask the rerankers about the candidates that the mentions have."""
    from resolvekit._core.model.capability_answers import RowAnswers

    if call.capabilities is None:
        return
    asked = [
        (
            mention.hit.surface,
            mention.context,
            mention.scope.for_capabilities,
            mention.answers or RowAnswers(),
            result,
        )
        for mention, result in mentions
    ]
    try:
        for (mention, _), answers in zip(
            mentions, call.capabilities.rerank(asked), strict=True
        ):
            if call.expired(mention.hit.pack_id):
                return
            mention.answers = replace(answers, settled=None)
            changed = answers.reranking is not None and answers.reranking.changes
            if changed or answers.failed is not None:
                _combine(mention, answers, call, keep_link=True)
    except TimeoutError:
        call.timed_out()


def _ask(
    mentions: list[_Mention], call: ParseCall, *, exact: bool
) -> Iterator[RowAnswers]:
    """Yield the capabilities' answers for each mention, or no answers without capabilities.

    Raises:
        TimeoutError: If a capability has to be called after the deadline.
    """
    from resolvekit._core.model.capability_answers import RowAnswers

    if call.capabilities is None:
        yield from repeat(RowAnswers(), len(mentions))
        return
    questions = [
        (m.hit.surface, m.scope.for_capabilities if exact else _open_scope(m))
        for m in mentions
    ]
    replies = call.capabilities.ask(questions, exact=exact)
    for mention, answers in zip(mentions, replies, strict=True):
        mention.answers = (
            answers if exact else answers.after_rejections(mention.answers)
        )
        yield mention.answers


def _open_scope(mention: _Mention) -> MentionScope:
    """Return the scope of the call without the domains that reject the mention."""
    scope = mention.scope.for_capabilities
    if mention.answers is None or not mention.answers.rejections:
        return scope
    return replace(scope, domains=mention.answers.open_domains(scope.domains))


def _combine(
    mention: _Mention,
    answers: RowAnswers,
    call: ParseCall,
    *,
    keep_link: bool = False,
) -> None:
    """Combine the answers for a mention with the match that it already has.

    Raises:
        TimeoutError: If time runs out and *keep_link* is set. Otherwise the
            mention becomes a failed lookup.
    """
    from resolvekit._core.model.result import ReasonCode

    built = mention.result
    if (
        call.capabilities is None
        or answers.decide_nothing
        or built is None
        or not _can_combine(built)
    ):
        return
    result = call.capabilities.combine(
        mention.hit.surface, context=mention.context, answers=answers, built=built
    )
    failed = _failed(result)
    if failed and keep_link and ReasonCode.TIMEOUT in result.reasons:
        raise TimeoutError
    if (
        not failed
        and _is_left_out(mention)
        and ReasonCode.CAPABILITY_REJECTED not in result.reasons
        and not _names_another(result, answers, built.entity_id)
    ):
        return
    if _is_common_word(mention) and result.reasons == built.reasons:
        return
    # The failures of the built-in match are recorded already.
    _decide(mention, result, call, record=failed and not _failed(built))


def _decide(
    mention: _Mention,
    result: ResolutionResult,
    call: ParseCall,
    *,
    record: bool = True,
    built_in: bool = False,
) -> None:
    """Set what the document reports for a mention, given its match.

    With *built_in*, no custom capability has a part in the match. A common word is
    then no mention.
    """
    from resolvekit._core.parse.detect import _LinkedSpan
    from resolvekit._core.parse.link import dropped_span, finish_span, is_common_name
    from resolvekit._core.parse.result import DroppedSpan

    context = mention.scope.context
    outcome = finish_span(
        mention.hit,
        result,
        backend=call.backend,
        min_score=mention.scope.min_score,
        include_nil=call.include_nil and mention.corrected_to is None,
        asked_types=(context.entity_types or ()) if context else (),
        failures=call.failures if record else None,
    )
    overridden = mention.answers is not None and mention.answers.overriding
    if built_in and (
        mention.hit.is_word
        or (
            isinstance(outcome, _LinkedSpan)
            and is_common_name(mention.hit, outcome, backend=call.backend)
        )
    ):
        outcome = dropped_span(mention.hit, "deny_list")
    if (
        mention.corrected_to is not None
        and not overridden
        and not isinstance(outcome, DroppedSpan)
    ):
        reason = _unconfirmed(mention, outcome, call)
        outcome = (
            outcome._replace(
                # A text that only lacks its accents is a correction too.
                is_spelling_correction=mention.hit.lookup_text is None
                or result.is_spelling_correction
            )
            if reason is None
            else dropped_span(mention.hit, reason)
        )
    mention.result, mention.outcome = result, outcome


def _unconfirmed(mention: _Mention, link: _LinkedSpan, call: ParseCall) -> str | None:
    """Return why the link of a corrected name is dropped, or None if it stands.

    It has to lead to an entity that the name was found for. An unaccented name can
    also be ambiguous, if one of its owners is a candidate that reaches the caller's
    threshold.
    """
    from resolvekit._core.linking.record_links import follow_successors

    owners = set(mention.corrected_to or ())
    if mention.hit.folded:
        store = call.backend._runner.store_for_domain(mention.hit.pack_id)
        owners |= {
            *follow_successors(
                mention.hit.entity_ids, store=store, as_of=mention.context.as_of
            )
        }
    if link.entity_id is not None:
        return None if link.entity_id in owners else "spelling_unconfirmed"
    scores = [
        candidate.score or 0.0
        for candidate in link.result.candidates
        if mention.hit.folded and candidate.entity_id in owners
    ]
    if not scores:
        return "spelling_unconfirmed"
    if max(scores) < (mention.scope.min_score or 0.0):
        return "below_threshold"
    return None


def _open_mentions(document: Document) -> list[_Mention]:
    """Return the mentions that a suggestion can still link.

    A mention is closed when it is linked, when it is ambiguous between entities
    that share its name, when a match() named an entity, when it is rejected
    in every domain of the call, when it is blocklisted, or when its lookup failed. It is also closed when
    another link or ambiguity overlaps it, since a suggestion loses to both. A
    corrected spelling stays open after its link, because the text as typed is not
    a stored name. Every mention is closed when the caller's threshold is above the
    score of any suggestion.
    """
    from resolvekit._core.engine.settle import MAX_SUGGESTION_SCORE
    from resolvekit._core.model.result import ReasonCode

    if (document.scope.min_score or 0.0) > MAX_SUGGESTION_SCORE:
        return []
    still_open = []
    for mention in _without_overlap(document):
        result, exact = mention.result, mention.answers
        if result is None or not _can_combine(result):
            continue
        if ReasonCode.SENTINEL_BLOCKED in result.reasons:
            continue
        if exact is None or exact.answers:
            continue
        if not _open_scope(mention).domains:
            continue
        if (
            mention.corrected_to is None
            and (_is_settled(mention) or result.is_ambiguous)
            and not (result.is_ambiguous and not _shares_name(mention.hit, result))
        ):
            continue
        still_open.append(mention)
    return still_open


def _rankable_mentions(
    document: Document,
) -> list[tuple[_Mention, ResolutionResult]]:
    """Return the mentions that a reranker can change, with their matches.

    These have candidates, and no stored name or code settles them. An unlinked
    mention that another link or ambiguity overlaps is left out.
    """
    from resolvekit._core.engine.settle import is_open

    free = {id(mention) for mention in _without_overlap(document)}
    rankable = []
    for mention in document.mentions:
        result = mention.result
        if result is None or not _can_combine(result) or _is_left_out(mention):
            continue
        if not (_is_settled(mention) or id(mention) in free):
            continue
        # A failed part of the search hides a decision that has candidates.
        decision = result._raw_decision if _failed(result) else result
        if decision is not None and is_open(decision):
            rankable.append((mention, result))
    return rankable


def _without_overlap(document: Document) -> Iterator[_Mention]:
    """Yield the mentions that no other linked or ambiguous mention overlaps."""
    mentions = document.mentions
    settled = [mention for mention in mentions if _is_settled(mention)]
    starts = sorted(mention.hit.start for mention in settled)
    ends = sorted(mention.hit.end for mention in settled)
    for mention in mentions:
        overlapping = bisect_left(starts, mention.hit.end) - bisect_right(
            ends, mention.hit.start
        )
        if overlapping == _is_settled(mention):  # Only the mention itself, or none.
            yield mention


def _failed(result: ResolutionResult) -> bool:
    from resolvekit._core.model.result import ResolutionStatus

    return result.status is ResolutionStatus.ERROR


def _can_combine(result: ResolutionResult) -> bool:
    """Whether a capability's answer can still count beside the built-in match.

    It does when only part of the search failed and nothing matched.
    """
    return not _failed(result) or result._raw_decision is not None


def _is_settled(mention: _Mention) -> bool:
    """Whether a mention is linked or ambiguous, reported or not."""
    from resolvekit._core.model.result import ResolutionStatus
    from resolvekit._core.parse.result import DroppedSpan

    if isinstance(mention.outcome, DroppedSpan):
        return _is_left_out(mention)
    return mention.outcome.status is not ResolutionStatus.NO_MATCH


def _is_left_out(mention: _Mention) -> bool:
    """Whether a mention is linked to a type in ``ParsePolicy.excluded_types``."""
    from resolvekit._core.parse.result import DroppedSpan

    outcome = mention.outcome
    return isinstance(outcome, DroppedSpan) and outcome.reason == "continent_excluded"


def _is_common_word(mention: _Mention) -> bool:
    """Whether a mention is dropped because its text is a common word."""
    from resolvekit._core.parse.result import DroppedSpan

    outcome = mention.outcome
    return isinstance(outcome, DroppedSpan) and outcome.reason == "deny_list"


def _names_another(
    result: ResolutionResult, answers: RowAnswers, entity_id: str | None
) -> bool:
    """Whether the capabilities add an entity other than *entity_id* to the result."""
    capabilities = {answer.capability for answer in answers.answers}
    return any(
        candidate.entity_id != entity_id
        for candidate in result.candidates
        if candidate.top_evidence
        and candidate.top_evidence[0].source_name in capabilities
    )


def _shares_name(hit: _RawHit, result: ResolutionResult) -> bool:
    """Whether an ambiguous result lists several owners of the detected name."""
    listed = {
        candidate.entity_id
        for candidate in (*result.candidates, *result._unlisted_exact)
    }
    return len(listed.intersection(hit.entity_ids)) > 1


# Output


def _assemble(document: Document) -> tuple[list[ParsedEntity], list[DroppedSpan]]:
    """Settle overlaps between packs, and build what the document reports."""
    from resolvekit._core.parse.detect import arbitrate_cross_pack
    from resolvekit._core.parse.result import DroppedSpan, ParsedEntity

    entities = [
        ParsedEntity(
            surface=span.surface,
            start=span.start,
            end=span.end,
            entity_id=span.entity_id,
            entity_type=span.entity_type,
            # Without the domain that detected it, a mention can link to another one.
            pack_id=(span.entity_id and span.result.pack_id) or span.pack_id,
            status=span.status,
            score=span.score,
            resolution=span.result,
            row_idx=document.row_idx,
            output=None,  # output pivot applied by caller if needed
            is_spelling_correction=span.is_spelling_correction,
        )
        for span in arbitrate_cross_pack(document.linked)
    ]
    outcomes = [
        span if isinstance(span, DroppedSpan) else span.outcome
        for span in document.spans
    ]
    # Another pack can link what one pack dropped. A failed pack is reported even so.
    linked = {(entity.start, entity.end) for entity in entities}
    return entities, [
        span
        for span in outcomes
        if isinstance(span, DroppedSpan)
        and (
            span.reason in ("lookup_failed", "capability_failed")
            or (span.start, span.end) not in linked
        )
    ]


def _warn_lost(documents: Iterable[list[DroppedSpan]]) -> None:
    """Warn once with the number of mentions that a failed capability took away."""
    lost = sum(
        len({(s.start, s.end) for s in dropped if s.reason == "capability_failed"})
        for dropped in documents
    )
    if lost:
        warnings.warn(
            f"{lost} mention(s) dropped because a capability failed; "
            "see dropped_spans and the log",
            ResolvekitWarning,
            skip_file_prefixes=(_PACKAGE,),
        )


def target_packs(domain: str | list[str] | None, backend: ParseBackend) -> list[str]:
    """Return the ordered list of pack IDs to detect over.

    When *domain* is None, defaults to all available packs (sorted for
    determinism).  A single string or list is intersected with the available
    packs, keeping the caller's order and naming each pack once. Unknown domains are skipped without an
    error, such as ``"org"`` on a geo-only resolver.
    """
    available = backend._runner.available_packs
    if domain is None:
        return sorted(available)
    requested = [domain] if isinstance(domain, str) else list(domain)
    return [p for p in dict.fromkeys(requested) if p in available]
