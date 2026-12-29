"""Custom matchers in resolve(), within one domain and across two."""

import asyncio
import functools
import logging
import pickle
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from types import ModuleType
from typing import Self, get_type_hints

import numpy as np
import pytest

import resolvekit as rk
from resolvekit import Resolver
from resolvekit.capabilities import (
    ConfidenceThreshold,
    DefaultMatching,
    ForDomain,
    FromRecords,
    FuzzyMatching,
    Match,
    Matcher,
    PreferTypes,
    Question,
    Reject,
)
from resolvekit.core.errors import (
    AmbiguousResolutionError,
    ResolutionError,
    UnknownCodeSystemError,
    UnknownDomainError,
)
from resolvekit.core.errors_base import FingerprintError
from resolvekit.core.model import (
    MatchTier,
    ReasonCode,
    ResolutionContext,
    ResolutionStatus,
)
from resolvekit.core.model.bulk_result import BulkResult
from resolvekit.core.model.matcher_answers import Answer, RowAnswers
from resolvekit.specs import Column

RESOLVED = ResolutionStatus.RESOLVED
AMBIGUOUS = ResolutionStatus.AMBIGUOUS
NO_MATCH = ResolutionStatus.NO_MATCH
ERROR = ResolutionStatus.ERROR

ROWS = [
    {"key": "A17", "name": "Aster Marine", "reg": "777", "kind": "company"},
    {"key": "B28", "name": "Beetle Tools", "reg": "778", "kind": "company"},
    {"key": "C1", "name": "Twin", "reg": "801", "kind": "company"},
    {"key": "C2", "name": "Twin", "reg": "802", "kind": "fund"},
    {"key": "D1", "name": "Cobalt Ferry North", "reg": "901", "kind": "company"},
    {"key": "D2", "name": "Cobalt Ferry South", "reg": "902", "kind": "fund"},
]


@dataclass(frozen=True)
class World:
    """A resolver and texts that built-in matching treats in a known way."""

    base: Resolver
    stored: tuple[str, str]
    typo: str
    other: str
    third: str
    shared: tuple[str, set[str]]
    unclear: str
    code: tuple[str, str]
    only: dict[str, frozenset[str]]
    tie: tuple[str, dict[str, str]]


@pytest.fixture(scope="module", params=["one", "two"])
def world(request):
    """One custom domain, or geo and org.

    ``other`` and ``third`` are in the second domain where there is one. ``only``
    is a filter that ``stored`` passes and ``other`` does not. ``tie`` is a name
    that no built-in rule settles, with the type and ID of each owner.
    """
    if request.param == "one":
        base = Resolver.from_records(
            ROWS,
            id="key",
            name="name",
            codes=["reg"],
            entity_type=Column("kind"),
            namespace="co",
            cache=False,
            warm=False,
        )
        case = World(
            base,
            stored=("Aster Marine", "co/A17"),
            typo="Astar Marine",
            other="co/C2",
            third="co/B28",
            shared=("Twin", {"co/C1", "co/C2"}),
            unclear="Cobalt Ferry",
            code=("reg", "777"),
            only={"entity_types": frozenset({"company"})},
            tie=("Twin", {"company": "co/C1", "fund": "co/C2"}),
        )
    else:
        base = Resolver.auto(
            domains=["geo", "org"],
            warm=False,
        )
        case = World(
            base,
            stored=("France", "country/FRA"),
            typo="Frnace",
            other="dc/s/WorldBank",
            third="AfricanDevelopmentBank",
            shared=("European Union", {"EuropeanUnion", "European_Union"}),
            unclear="Central American Bank",
            code=("iso3", "FRA"),
            only={"entity_types": frozenset({"geo.country"})},
            tie=(
                "African Development Bank",
                {
                    "geo.region": "undata-geo/G00700400",
                    "org.development_finance_provider": "AfricanDevelopmentBank",
                },
            ),
        )
    with base:
        yield case


UNKNOWN = "zzqx unknown"


# A name whose first 11 letters are a name too.
LONG = "Long Prefix Shipping"


def fixed(*matches: Match, calls: list[list[str]] | None = None) -> Callable:
    """A function that gives every text the same matches."""

    def answer(questions: list[Question]) -> list[list[Match]]:
        if calls is not None:
            calls.append([question.text for question in questions])
        return [list(matches) for _ in questions]

    return answer


def exact(*matches: Match, name="register", **kwargs) -> Matcher:
    return Matcher(name, fixed(*matches, **kwargs), evidence="exact")


def inexact(*matches: Match, name="model", accept_from=0.8, **kwargs) -> Matcher:
    return Matcher(
        name, fixed(*matches, **kwargs), evidence="inexact", accept_from=accept_from
    )


def ask(base: Resolver, text: str, *matchers: Matcher, **kwargs):
    with base.variant(capabilities=[*base.capabilities, *matchers]) as resolver:
        return resolver.resolve(text, **kwargs)


def ids(result) -> list[str]:
    return [candidate.entity_id for candidate in result.candidates]


def same_decision(result, built) -> bool:
    return result.to_dict() == built.to_dict()


# How answers combine: exact answers


def test_exact_answer_for_text_that_is_not_stored(world):
    for text in (UNKNOWN, world.typo, world.unclear):
        result = ask(world.base, text, exact(Match(id=world.other)))
        assert (result.status, result.entity_id) == (RESOLVED, world.other)
        assert result.confidence == 0.95
        assert result.reasons == (ReasonCode.MATCHER_EXACT,)
        assert result.match_tier is MatchTier.EXACT_CODE
        assert not result.is_spelling_correction
        assert ids(result)[0] == world.other
    assert world.base.resolve_id(world.typo) == world.stored[1]


def test_exact_answer_that_owns_the_stored_text(world):
    text, owners = world.shared
    for owner in owners:
        result = ask(world.base, text, exact(Match(id=owner)))
        assert (result.status, result.entity_id) == (RESOLVED, owner)
        assert result.reasons == (ReasonCode.MATCHER_EXACT,)


def test_exact_answer_that_agrees_with_the_built_in_match(world):
    texts = [world.stored[0], world.code[1], world.typo]
    for text in texts:
        built = world.base.resolve(text)
        agrees = exact(Match(id=built.entity_id))
        result = ask(world.base, text, agrees, min_tier="exact")
        assert (result.status, result.entity_id) == (RESOLVED, built.entity_id)
        assert result.confidence == max(0.95, built.confidence)
        assert result.candidates[0].confidence == result.confidence
        assert result.match_tier is MatchTier.EXACT_CODE
        assert result.reasons == (ReasonCode.MATCHER_EXACT,)
        assert not result.is_spelling_correction
    if world.code[0] == "iso3":
        assert max(world.base.resolve(text).confidence for text in texts) > 0.95


def test_exact_answer_for_text_that_belongs_to_another_entity(world):
    text, owner = world.stored
    for stored in (text, world.code[1]):
        result = ask(world.base, stored, exact(Match(id=world.other)))
        assert (result.status, result.entity_id) == (AMBIGUOUS, None)
        assert set(ids(result)[:2]) == {owner, world.other}
        assert result.reasons == (ReasonCode.MATCHER_CONFLICT,)

    text, owners = world.shared
    result = ask(world.base, text, exact(Match(id=world.third)))
    assert result.status is AMBIGUOUS
    assert {*owners, world.third} <= set(ids(result))


@pytest.mark.parametrize("apart", [False, True])
def test_several_exact_answers_for_different_entities(world, apart):
    matches = [Match(id=world.other), Match(id=world.third)]
    matchers = (
        [exact(match, name=f"m{i}") for i, match in enumerate(matches)]
        if apart
        else [exact(*matches)]
    )
    result = ask(world.base, UNKNOWN, *matchers)
    assert result.status is AMBIGUOUS
    assert set(ids(result)) == {world.other, world.third}
    assert result.reasons == (ReasonCode.MATCHER_CONFLICT,)
    # An owner among them does not outrank the other answer.
    text, owner = world.stored
    result = ask(world.base, text, exact(Match(id=owner), Match(id=world.other)))
    assert result.status is AMBIGUOUS


def test_exact_answer_in_no_loaded_domain(world):
    missing = exact(Match(id="nowhere/1"))
    result = ask(world.base, UNKNOWN, missing)
    assert result.status is NO_MATCH
    assert result.reasons == (ReasonCode.MATCHER_UNKNOWN_ENTITY,)

    # The built-in guess becomes a candidate.
    result = ask(world.base, world.typo, missing)
    assert (result.status, result.entity_id) == (NO_MATCH, None)
    assert world.stored[1] in ids(result)
    assert result.reasons == (ReasonCode.MATCHER_UNKNOWN_ENTITY,)


def test_exact_answer_in_no_loaded_domain_against_other_evidence(world):
    text, owner = world.stored
    result = ask(world.base, text, exact(Match(id="nowhere/1")))
    assert (result.status, ids(result)[0]) == (AMBIGUOUS, owner)
    assert result.reasons == (ReasonCode.MATCHER_CONFLICT,)

    both = exact(Match(id="nowhere/1"), Match(id=world.other))
    result = ask(world.base, UNKNOWN, both)
    assert (result.status, ids(result)) == (AMBIGUOUS, [world.other])


def test_exact_answer_that_the_filters_exclude(world):
    matcher = exact(Match(id=world.other))
    result = ask(world.base, UNKNOWN, matcher, context=world.only)
    assert result.status is NO_MATCH
    assert result.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)
    # A spelling correction is no reason to ignore a certain answer.
    result = ask(world.base, world.typo, matcher, context=world.only)
    assert result.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)

    text = world.stored[0]
    result = ask(world.base, text, matcher, context=world.only)
    assert same_decision(result, world.base.resolve(text, context=world.only))
    assert result.is_resolved


def test_suggestion_that_the_filters_exclude(world):
    away = Match(id=world.other, score=0.9)
    result = ask(world.base, UNKNOWN, inexact(away), context=world.only)
    assert result.status is NO_MATCH
    assert result.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)

    # The built-in match stands, and so does a suggestion that passes.
    result = ask(world.base, world.typo, inexact(away), context=world.only)
    assert result.entity_id == world.stored[1]
    near = Match(id=world.stored[1], score=0.85)
    result = ask(world.base, UNKNOWN, inexact(away, near), context=world.only)
    assert result.entity_id == world.stored[1]
    # Below its threshold, the excluded suggestion says nothing.
    weak = inexact(Match(id=world.other, score=0.5))
    result = ask(world.base, UNKNOWN, weak, context=world.only)
    built = world.base.resolve(UNKNOWN, context=world.only)
    assert result.reasons == built.reasons


def rejects(name="blocklist") -> Matcher:
    return Matcher(name, lambda asked: [Reject() for _ in asked], evidence="exact")


def test_a_rejected_text_has_no_match(world):
    calls = []
    guess = inexact(Match(id=world.other, score=0.9), calls=calls)
    selection = [*world.base.capabilities, rejects(), guess, ConfidenceThreshold(0)]
    kinds = list(world.tie[1])
    with world.base.variant(capabilities=selection) as resolver:
        for text in (world.stored[0], world.code[1], world.typo, UNKNOWN):
            for options in (
                {},
                {"min_tier": "exact"},
                {"prefer_types": kinds},
                {"context": world.only},
            ):
                result = resolver.resolve(text, **options)
                assert (result.status, result.entity_id) == (NO_MATCH, None)
                assert result.reasons == (ReasonCode.MATCHER_REJECTED,)
                [row] = resolver.bulk(values=[text], **options).source
                assert same_decision(row, result)
        assert calls == []

        result = resolver.resolve(world.stored[0])
        # The entity that the text would have matched is still in view.
        assert ids(result)[0] == world.stored[1]
        card = result.explain(verbosity="full")
        assert card.status is NO_MATCH
        assert "blocklist: rejected" in card.as_text()
        [event] = [e for e in card.trace_events if e["source"] == "matchers"]
        assert event["data"]["reasons"] == ["matcher_rejected"]
        assert event["data"]["rejected_by"] == ["blocklist"]
        with pytest.raises(ResolutionError) as raised:
            resolver.require_id(world.stored[0])
        assert "blocklist" in (raised.value.hint or "")


def test_a_rejection_against_another_exact_answer(world):
    text, owner = world.stored
    for typed in (text, UNKNOWN):
        for named in (owner, world.other):
            for matchers in (
                [rejects(), exact(Match(id=named))],
                [exact(Match(id=named)), rejects()],
            ):
                result = ask(world.base, typed, *matchers, prefer_types="company")
                assert (result.status, result.entity_id) == (AMBIGUOUS, None)
                assert result.reasons == (ReasonCode.MATCHER_CONFLICT,)
                assert named in ids(result)
    # The other answer cannot be the result, so nothing contradicts the rejection.
    away = exact(Match(id=world.other))
    result = ask(world.base, UNKNOWN, rejects(), away, context=world.only)
    assert result.reasons == (ReasonCode.MATCHER_REJECTED,)
    # An answer outside the loaded data leaves nothing to choose from.
    result = ask(world.base, UNKNOWN, rejects(), exact(Match(id="nowhere/1")))
    assert result.reasons == (ReasonCode.MATCHER_UNKNOWN_ENTITY,)


def test_a_rejection_counts_only_in_the_domains_of_the_matcher():
    with Resolver.auto(domains=["geo", "org"], warm=False) as base:
        in_org = ForDomain("org", [rejects()])
        tied = "African Development Bank"
        assert base.resolve(tied).status is AMBIGUOUS
        result = ask(base, tied, in_org)
        assert result.entity_id == base.resolve_id(tied, domain="geo")
        assert ask(base, "France", in_org).entity_id == "country/FRA"
        result = ask(base, "World Bank", in_org)
        assert result.reasons == (ReasonCode.MATCHER_REJECTED,)
        # An answer in another domain does not contradict the rejection.
        kenya, bank = Match(id="country/KEN"), Match(id="dc/s/WorldBank")
        assert ask(base, UNKNOWN, in_org, exact(kenya)).entity_id == kenya.id
        result = ask(base, UNKNOWN, in_org, exact(bank))
        assert result.reasons == (ReasonCode.MATCHER_CONFLICT,)

        # An inexact matcher is asked about the other domain, and only about it.
        calls = []

        def guess(match, text, *matchers):
            asked = []

            def suggest(questions):
                asked.extend(question.domains for question in questions)
                return [[match] for _ in questions]

            model = Matcher("model", suggest, evidence="inexact", accept_from=0.8)
            result = ask(base, text, *matchers, model)
            calls.append(asked)
            return result

        near = Match(id="country/KEN", score=0.85)
        for text in (UNKNOWN, "World Bank"):
            result = guess(near, text, in_org)
            assert (result.entity_id, calls[-1]) == ("country/KEN", [{"geo"}])
            assert result.match_tier is MatchTier.SUGGESTED
            assert "dc/s/WorldBank" not in ids(result)
        selection = [*base.capabilities, in_org, inexact(near)]
        with base.variant(capabilities=selection) as resolver:
            card = resolver.resolve("World Bank").explain()
            assert card.entity_id == "country/KEN"
            assert "blocklist: rejected" in card.as_text()
        # The text is stored in the open domain, so there is nothing to suggest.
        assert guess(near, "France", in_org).entity_id == "country/FRA"
        assert calls[-1] == []
        for match in (
            Match(id="dc/s/WorldBank", score=0.85),
            Match(id="country/KEN", score=0.5),
        ):
            result = guess(match, "World Bank", in_org)
            assert result.reasons == (ReasonCode.MATCHER_REJECTED,)
            # What the text would have matched is still in view.
            assert ids(result)[0] == "dc/s/WorldBank"
        assert ids(result)[-1] == "country/KEN"


def test_an_owner_in_a_rejected_domain_is_a_candidate_only_of_no_match():
    bank = Match(id="dc/s/WorldBank")
    with Resolver.auto(domains=["geo", "org"], warm=False) as base:
        in_geo = ForDomain("geo", [rejects()])
        result = ask(base, "Georgia", in_geo)
        assert result.reasons == (ReasonCode.MATCHER_REJECTED,)
        assert ids(result)[0] == "country/GEO"
        # It is no rival of another answer.
        assert ask(base, "Jersey", in_geo, exact(bank)).entity_id == bank.id
        everywhere = ask(base, "Jersey", rejects(), exact(bank))
        assert (everywhere.status, ids(everywhere)) == (AMBIGUOUS, [bank.id])
        unknown = ask(base, "Jersey", in_geo, exact(Match(id="nowhere/1")))
        assert unknown.reasons == (ReasonCode.MATCHER_UNKNOWN_ENTITY,)


def test_the_hints_of_a_question_can_be_read():
    assert get_type_hints(Question)["context"] is ResolutionContext


def test_only_an_exact_matcher_can_reject(world):
    matcher = replace(rejects(), evidence="inexact", accept_from=0.5)
    result = ask(world.base, UNKNOWN, matcher)
    assert result.reasons == (ReasonCode.MATCHER_FAILED,)


def test_a_question_holds_the_context_and_the_domains_of_its_row(world):
    asked = []

    def record(questions):
        asked.extend(questions)
        return [[] for _ in questions]

    matcher = Matcher("register", record, evidence="exact")
    domain = world.base.domains[0]
    ask(
        world.base,
        UNKNOWN,
        matcher,
        context={"entity_types": {"geo.country"}},
        domain=domain,
    )
    ask(world.base, UNKNOWN, ForDomain(domain, [matcher]))
    ask(world.base, UNKNOWN, matcher)
    contexts = [
        ResolutionContext(entity_types={"geo.country"}),
        *[ResolutionContext()] * 2,
    ]
    assert [question.context for question in asked] == contexts
    assert [question.domains for question in asked] == [
        {domain},
        {domain},
        {*world.base.domains},
    ]


# How answers combine: suggestions


@pytest.mark.parametrize(("score", "confidence"), [(0.8, 0.8), (0.97, 0.89)])
def test_one_suggestion_when_nothing_else_matches(world, score, confidence):
    result = ask(world.base, UNKNOWN, inexact(Match(id=world.other, score=score)))
    assert (result.status, result.entity_id) == (RESOLVED, world.other)
    assert result.confidence == confidence
    assert result.match_tier is MatchTier.SUGGESTED
    assert result.reasons == (ReasonCode.MATCHER_SUGGESTION,)
    assert not result.is_spelling_correction


def test_suggestion_for_the_built_in_match(world):
    built = world.base.resolve(world.typo)
    match = Match(id=world.stored[1], score=0.99)
    result = ask(world.base, world.typo, inexact(match))
    assert built.is_resolved
    assert same_decision(result, built)


def test_suggestion_when_the_built_in_result_is_ambiguous(world):
    built = world.base.resolve(world.unclear)
    assert built.status is AMBIGUOUS
    result = ask(
        world.base, world.unclear, inexact(Match(id=world.stored[1], score=0.99))
    )
    assert (result.status, result.reasons) == (AMBIGUOUS, built.reasons)
    assert world.stored[1] in ids(result)
    assert set(ids(result)) >= set(ids(built)[:5])


def test_several_matchers_suggest_one_entity(world):
    result = ask(
        world.base,
        UNKNOWN,
        # The highest score misses its own threshold, so it does not count.
        inexact(Match(id=world.other, score=0.88), name="strict", accept_from=0.95),
        inexact(Match(id=world.other, score=0.6), name="low", accept_from=0.5),
        inexact(Match(id=world.other, score=0.7), name="mid", accept_from=0.5),
    )
    assert (result.entity_id, result.confidence) == (world.other, 0.7)


def test_two_suggested_entities(world):
    matcher = inexact(
        Match(id=world.other, score=0.9), Match(id=world.third, score=0.85)
    )
    result = ask(world.base, UNKNOWN, matcher)
    assert result.status is AMBIGUOUS
    assert ids(result) == [world.other, world.third]
    assert result.reasons == (ReasonCode.MATCHER_CONFLICT,)

    # The conflict leaves out the guesses that built-in matching rejected.
    guess = "Cobalt Fary Noth" if "co/" in world.other else "tie"
    built = world.base.resolve(guess)
    assert built.status is NO_MATCH
    assert built.candidates
    result = ask(world.base, guess, matcher)
    assert ids(result) == [world.other, world.third]


def test_suggestion_for_another_entity_than_the_built_in_match(world):
    result = ask(world.base, world.typo, inexact(Match(id=world.other, score=0.9)))
    assert (result.status, result.entity_id) == (AMBIGUOUS, None)
    assert ids(result)[:2] == [world.stored[1], world.other]
    assert result.reasons == (ReasonCode.MATCHER_CONFLICT,)


def test_suggestion_below_its_threshold(world):
    weak = inexact(Match(id=world.other, score=0.79))
    for text in (UNKNOWN, world.typo):
        built = world.base.resolve(text)
        result = ask(world.base, text, weak)
        assert (result.status, result.entity_id, result.reasons) == (
            built.status,
            built.entity_id,
            built.reasons,
        )
        assert ids(result) == [*ids(built), world.other]
        assert result.candidates[-1].match_tier is MatchTier.SUGGESTED


@pytest.mark.parametrize("make", [exact, inexact])
def test_built_in_error_stays_an_error(world, make, monkeypatch):
    score = None if make is exact else 0.9
    matcher = make(Match(id=world.other, score=score))
    capabilities = [*world.base.capabilities, matcher]
    with world.base.variant(capabilities=capabilities) as resolver:
        for domain in resolver.domains:
            for source in resolver._runner._runners[domain]._sources:
                if source.tier is MatchTier.FUZZY or source.tier is MatchTier.FTS:
                    monkeypatch.setattr(source, "generate", _broken)
        result = resolver.resolve(UNKNOWN)
    assert (result.status, result.entity_id) == (ERROR, None)


def _broken(*_args):
    raise OSError("disk")


def test_unknown_suggestion_is_never_dropped_silently(world):
    missing = Match(id="nowhere/1", score=0.9)
    result = ask(world.base, UNKNOWN, inexact(missing))
    assert result.status is NO_MATCH
    assert result.reasons == (ReasonCode.MATCHER_UNKNOWN_ENTITY,)
    # A weaker suggestion stays in view.
    weak = Match(id=world.other, score=0.5)
    result = ask(world.base, UNKNOWN, inexact(missing, weak))
    assert result.reasons == (ReasonCode.MATCHER_UNKNOWN_ENTITY,)
    assert ids(result) == [world.other]
    found = Match(id=world.other, score=0.9)
    assert ask(world.base, UNKNOWN, inexact(missing, found)).status is AMBIGUOUS
    assert ask(world.base, world.typo, inexact(missing)).status is AMBIGUOUS


# Which texts are sent


def test_who_is_asked(world):
    first, second = [], []
    matchers = [
        exact(calls=first),
        inexact(Match(id=world.other, score=0.9), calls=second),
    ]
    capabilities = [*world.base.capabilities, *matchers]
    with world.base.variant(capabilities=capabilities) as resolver:
        for text in (world.stored[0], world.code[1], world.typo, UNKNOWN):
            resolver.resolve(text)
        assert first == [[world.stored[0]], [world.code[1]], [world.typo], [UNKNOWN]]
        assert second == [[world.typo], [UNKNOWN]]

        # None of these reaches a function.
        first.clear()
        for text in ("", "  ", "n/a", None):
            resolver.resolve(text)
        system, value = world.code
        assert resolver.resolve_id(value, from_system=system) == world.stored[1]
        assert [
            row.entity_id for row in resolver.bulk(values=[value], from_system=system)
        ] == [world.stored[1]]
        assert (
            resolver.snap(query=world.typo, candidates=[world.stored[0]])
            == world.stored[1]
        )

        resolver.suggest(world.stored[0][:4])
        assert first == []
        assert len(second) == 2


def test_matchers_without_an_answer_change_nothing(world):
    capabilities = [*world.base.capabilities, exact(), inexact()]
    with world.base.variant(capabilities=capabilities) as resolver:
        for text in (
            world.stored[0],
            world.code[1],
            world.typo,
            world.shared[0],
            world.unclear,
            UNKNOWN,
        ):
            assert same_decision(resolver.resolve(text), world.base.resolve(text))


def test_an_exact_answer_leaves_nothing_to_suggest(world):
    calls = []
    result = ask(
        world.base,
        UNKNOWN,
        inexact(Match(id=world.third, score=1), calls=calls),
        exact(Match(id=world.other)),
    )
    assert (result.entity_id, calls) == (world.other, [])


def test_text_is_stored_only_within_the_filters(world):
    text, owner = world.stored
    calls = []
    away = Match(id=world.other, score=0.9)
    if "co/" in owner:
        context = {"entity_types": {"fund"}}
    else:
        context = {"entity_types": {"org.organization"}}
    capabilities = [*world.base.capabilities, inexact(away, calls=calls)]
    with world.base.variant(capabilities=capabilities) as resolver:
        # A code whose owners are excluded still blocks a suggestion.
        assert resolver.resolve_id(world.code[1], context=context) != world.other
        assert calls == []
        resolver.resolve(text, context=context)
        assert calls == [[text]]


def test_text_is_cut_before_it_is_sent():
    calls = []
    with Resolver.from_records(
        ROWS, id="key", name="name", cache=False, warm=False
    ) as base:
        limit = base._max_query_length
        ask(base, "x" * (limit + 5), exact(calls=calls))
    assert calls == [["x" * limit]]


def test_a_name_from_a_matcher_is_not_cut():
    # The first 11 letters of the longer name are the name of another entity.
    rows = [
        {"key": "short", "name": LONG[:11]},
        {"key": "long", "name": LONG},
    ]
    matcher = Matcher(
        "register",
        lambda questions: [[Match(name=LONG)] for _ in questions],
        evidence="exact",
    )
    with Resolver.from_records(
        rows,
        id="key",
        name="name",
        cache=False,
        warm=False,
        max_query_length=11,
        capabilities=[DefaultMatching(), matcher],
    ) as resolver:
        assert resolver.resolve_id("zzqx") == "custom/long"
        crosswalk = resolver.bulk(values=["zzqx"]).to_crosswalk()
        assert crosswalk._get("zzqx") == "custom/long"


def test_without_exact_matching_no_text_is_stored():
    calls = []
    matcher = inexact(Match(name="Beetle Tools", score=0.9), calls=calls)
    with Resolver.from_records(
        ROWS,
        id="key",
        name="name",
        cache=False,
        warm=False,
        capabilities=[FuzzyMatching(), matcher],
    ) as resolver:
        result = resolver.resolve("Aster Marine")
    assert calls == [["Aster Marine"]]
    assert "custom/B28" in ids(result)


# References


def test_references_report_how_they_matched(world):
    system, value = world.code
    text, owner = world.stored
    for match, tier in (
        (Match(id=owner), MatchTier.EXACT_CODE),
        (Match(code=(system, value)), MatchTier.EXACT_CODE),
        (Match(name=text), MatchTier.EXACT_NAME),
    ):
        result = ask(world.base, UNKNOWN, exact(match), min_tier="exact")
        assert (result.entity_id, result.match_tier) == (owner, tier)

    result = ask(world.base, UNKNOWN, exact(Match(name=world.typo)))
    assert result.reasons == (ReasonCode.MATCHER_UNKNOWN_ENTITY,)
    with pytest.raises(UnknownCodeSystemError):
        ask(world.base, UNKNOWN, exact(Match(code=("nope", "1"))))


def test_names_follow_the_built_in_rules(world):
    text, owners = world.shared
    built = world.base.resolve(text)
    result = ask(world.base, UNKNOWN, exact(Match(name=text)))
    if built.is_resolved:
        assert result.entity_id == built.entity_id
    else:
        assert (result.status, set(ids(result))) == (AMBIGUOUS, owners)


def test_a_shared_name_follows_the_type_preference(world):
    text, owners = world.tie
    kinds = list(owners)
    named = Match(name=text)
    calls = []
    plain = [*world.base.capabilities, exact(named, calls=calls)]
    for typed in (text, UNKNOWN):
        with world.base.variant(capabilities=plain) as resolver:
            # Each preference has its own decision in the cache.
            for kind, owner in owners.items():
                result = resolver.resolve(typed, prefer_types=kind)
                assert (result.status, result.entity_id) == (RESOLVED, owner)
                assert result.reasons == (ReasonCode.MATCHER_EXACT,)
                card = result.explain()
                assert card.entity_id == owner
                [rule] = card.applied_rules
                assert f'prefer_types="{kind}"' in rule
                assert all(entity_id in rule for entity_id in owners.values())
                rows = resolver.bulk(values=[typed], prefer_types=kind)
                assert [row.entity_id for row in rows] == [owner]
            assert resolver.resolve(typed).status is AMBIGUOUS
            both = resolver.resolve(typed, prefer_types=kinds)
            assert (both.status, set(ids(both))) == (AMBIGUOUS, {*owners.values()})

        preferred = [*plain, PreferTypes(kinds[1])]
        with world.base.variant(capabilities=preferred) as resolver:
            assert resolver.resolve_id(typed) == owners[kinds[1]]
            [rule] = resolver.resolve(typed).explain().applied_rules
            assert f'PreferTypes("{kinds[1]}")' in rule
            assert resolver.resolve(typed, prefer_types=None).status is AMBIGUOUS
            [mention] = resolver.parse(f"Paid to {text}")
            assert mention.entity_id == owners[kinds[1]]

        guess = inexact(Match(name=text, score=0.85))
        result = ask(world.base, UNKNOWN, guess, prefer_types=kinds[0])
        assert result.entity_id == owners[kinds[0]]

    # A suggestion meets the built-in match that the preference chose.
    own, rival = owners.values()
    guess = Match(id=rival, score=0.85)
    answer = Answer("model", frozenset(world.base.domains), 0.8, guess)
    selection = [*world.base.capabilities, PreferTypes(kinds[0]), inexact()]
    with world.base.variant(capabilities=selection) as resolver:
        built = world.base.resolve(text)
        assert built.status is AMBIGUOUS
        result = resolver._resolve_one(
            text,
            context=None,
            matcher_answers=RowAnswers(answers=(answer,)),
            built=built,
        )
        assert result.reasons == (ReasonCode.MATCHER_CONFLICT,)
        assert ids(result) == [own, rival]
        card = result.explain()
        assert (card.status, card.applied_rules) == (AMBIGUOUS, [])

    # Two answers differ, whatever the preference says.
    apart = exact(*(Match(id=owner) for owner in owners.values()))
    result = ask(world.base, UNKNOWN, apart, prefer_types=kinds[0])
    assert result.reasons == (ReasonCode.MATCHER_CONFLICT,)
    # The text belongs to one owner, and the preference picks the other.
    text = world.base.entity(owners[kinds[0]]).codes_dict.get("reg")
    if text is not None:
        result = ask(world.base, text, exact(named), prefer_types=kinds[1])
        assert result.reasons == (ReasonCode.MATCHER_CONFLICT,)


def test_a_country_comes_before_an_agency_named_after_it():
    agency = "org/oecd:agency:CYP:1"
    with Resolver.auto(domains=["geo", "org"], warm=False) as base:
        assert ("Cyprus", agency) in list(base.names(domain="org"))
        assert ask(base, UNKNOWN, exact(Match(name="Cyprus"))).entity_id == (
            "country/CYP"
        )
        result = ask(
            base, UNKNOWN, exact(Match(name="Cyprus")), context={"country": "CYP"}
        )
        assert result.entity_id == "country/CYP"
        # The agency does not stand in for a country that the context rules out.
        result = ask(
            base, UNKNOWN, exact(Match(name="Cyprus")), context={"country": "GRC"}
        )
        assert result.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)
        # The agency owns the name too, so naming it by ID settles the text.
        assert ask(base, "Cyprus", exact(Match(id=agency))).entity_id == agency


def test_scope_of_a_matcher():
    calls = []
    matcher = exact(Match(code=("iso3", "KEN")), calls=calls)
    with Resolver.auto(domains=["geo", "org"], warm=False) as base:
        for scope, entity_id in (("geo", "country/KEN"), ("org", None)):
            selection = [*base.capabilities, ForDomain(scope, [matcher])]
            with base.variant(capabilities=selection) as resolver:
                assert resolver.resolve(UNKNOWN).entity_id == entity_id
                calls.clear()
                # The row allows no domain in which the answer could be found.
                away = "org" if scope == "geo" else "geo"
                assert resolver.resolve(UNKNOWN, domain=away).status is NO_MATCH
                assert calls == []
                assert [
                    [m.name for m in resolver.profile.for_domain(d).matchers]
                    for d in (scope, away)
                ] == [["register"], []]

        # One object in both domains is asked once.
        both = [ForDomain(domain, [matcher]) for domain in ("geo", "org")]
        with base.variant(capabilities=[*base.capabilities, *both]) as resolver:
            assert resolver.resolve_id(UNKNOWN) == "country/KEN"
        assert len(calls) == 1


# Policies, review and crosswalks


def test_min_tier_asks_for_no_suggestion(world):
    calls, certain = [], []
    match = Match(id=world.other, score=0.89)
    selection = [
        *world.base.capabilities,
        exact(calls=certain),
        inexact(match, calls=calls),
    ]
    with world.base.variant(capabilities=selection) as resolver:
        for min_tier in ("fts", "acronym", "exact"):
            for text in (UNKNOWN, world.typo, world.unclear):
                result = resolver.resolve(text, min_tier=min_tier)
                built = world.base.resolve(text, min_tier=min_tier)
                assert same_decision(result, built)
                [row] = resolver.bulk(values=[text], min_tier=min_tier).source
                assert same_decision(row, built)
                assert row.explain().status is result.explain().status
        assert calls == []
        assert [UNKNOWN] in certain
        # The decision with a suggestion has its own place in the cache.
        assert resolver.resolve_id(UNKNOWN) == world.other
        assert resolver.resolve(UNKNOWN, min_tier="fts").status is NO_MATCH
        assert calls == [[UNKNOWN]]


def test_preferences_do_not_settle_a_conflict(world):
    text, _ = world.stored
    kind = "company" if "co/" in world.stored[1] else "geo"
    matcher = exact(Match(id=world.other))
    result = ask(world.base, text, matcher, prefer_types=kind)
    assert result.reasons == (ReasonCode.MATCHER_CONFLICT,)
    result = ask(world.base, text, matcher, PreferTypes(kind))
    assert result.status is AMBIGUOUS


def test_crosswalk_takes_exact_answers_and_reviews_suggestions(world, tmp_path):
    owner = world.stored[1]
    certain = ask(world.base, "one", exact(Match(id=owner)))
    suggested = ask(world.base, UNKNOWN, inexact(Match(id=owner, score=1)))
    rows = BulkResult(
        values=[certain, suggested], source=[certain, suggested], kind="list"
    )
    for min_tier in ("exact", None):
        path = tmp_path / "review.csv"
        rows.to_review(path, min_tier=min_tier)
        review = path.read_text()
        assert UNKNOWN in review
        assert "one," not in review
        with pytest.warns(UserWarning):
            crosswalk = rows.to_crosswalk(min_tier=min_tier)
        assert crosswalk._get("one") == owner
        assert UNKNOWN not in crosswalk


# Failure, time, cache and explanation


@pytest.mark.parametrize(
    "function",
    [
        _broken,
        lambda asked: None,
        lambda asked: [],
        lambda asked: [[], []],
        lambda asked: [None],
        lambda asked: [Reject],
        lambda asked: [[Reject()]],
        lambda asked: "A",
        lambda asked: [[Match(id="co/A17", score=0.4)]],
        lambda asked: [["co/A17"]],
        lambda asked: [Match(id="co/A17")],
        lambda asked: (_ for _ in ()).throw(TimeoutError("client")),
    ],
)
def test_failed_call_is_an_error_and_is_not_cached(world, function, caplog):
    calls = []

    def flaky(questions):
        calls.append(questions)
        if len(calls) == 1:
            return function(questions)
        return [[Match(id=world.other)] for _ in questions]

    matcher = Matcher("register", flaky, evidence="exact")
    capabilities = [*world.base.capabilities, matcher]
    with (
        world.base.variant(capabilities=capabilities) as resolver,
        caplog.at_level(logging.WARNING),
    ):
        result = resolver.resolve(world.stored[0])
        assert (result.status, result.entity_id) == (ERROR, None)
        assert result.reasons == (ReasonCode.MATCHER_FAILED,)
        assert "register" in caplog.text
        assert len(calls) == 1
        assert ReasonCode.MATCHER_FAILED.value in result.explain().as_text()
        assert len(calls) == 1
        assert resolver.resolve(world.stored[0]).status is AMBIGUOUS
        assert len(calls) == 2


@pytest.mark.parametrize(
    "reply",
    [
        lambda text: {text: []},
        lambda text: [[], [Match(name=text)]],
        lambda text: [Match(name=text)],
        lambda text: [[text]],
        lambda text: [[Match(name=text, score=0.5)]],
    ],
)
def test_the_log_of_an_invalid_reply_leaves_out_the_texts(world, reply, caplog):
    secret = "Account 991 of Jane Doe"
    matcher = Matcher("register", lambda asked: reply(asked[0].text), evidence="exact")
    result = ask(world.base, secret, matcher)
    assert result.reasons == (ReasonCode.MATCHER_FAILED,)
    assert "register" in caplog.text
    assert "991" not in caplog.text


def _mapping(texts):
    return {text: [] for text in texts}


def _lowered(texts):
    return [[] for text in texts if text.lower()]


@pytest.mark.parametrize(
    ("function", "cause"), [(_mapping, "got dict"), (_lowered, "question.text")]
)
def test_the_log_says_why_a_function_that_expects_texts_fails(
    world, function, cause, caplog
):
    # The message is all that tells the author what to change.
    matcher = Matcher("register", function, evidence="exact")
    result = ask(world.base, UNKNOWN, matcher)
    assert result.reasons == (ReasonCode.MATCHER_FAILED,)
    assert cause in caplog.text


def test_errors_and_explanations_name_what_a_matcher_said(world):
    """An answer outside the loaded data shows up wherever the user looks."""
    typo = "co/NOPE "
    selection = [*world.base.capabilities, exact(Match(id=typo))]
    with world.base.variant(capabilities=selection) as resolver:
        for text in (UNKNOWN, world.stored[0]):
            card = resolver.resolve(text).explain()
            for rendered in (card.as_text(), card.as_markdown(), card.as_json()):
                assert "register" in rendered
                assert typo in rendered
        for call, status in (
            (lambda: resolver.require_id(UNKNOWN), NO_MATCH),
            (lambda: resolver.bulk(values=[UNKNOWN], not_found="raise"), NO_MATCH),
            (lambda: resolver.require_id(world.stored[0]), AMBIGUOUS),
            (lambda: resolver.resolve_id(world.stored[0]), AMBIGUOUS),
            (lambda: resolver.resolve(world.stored[0], to="name"), AMBIGUOUS),
            (lambda: resolver.entity(world.stored[0]), AMBIGUOUS),
        ):
            with pytest.raises(ResolutionError) as raised:
                call()
            assert raised.value.status is status
            advice = raised.value.hint or ""
            assert "register" in advice
            assert repr(typo) in advice
            assert "entity_types" not in advice

    selection = [
        *world.base.capabilities,
        Matcher("register", _broken, evidence="exact"),
    ]
    with world.base.variant(capabilities=selection) as resolver:
        with pytest.raises(ResolutionError) as raised:
            resolver.require_id(UNKNOWN)
        assert "register" in (raised.value.hint or "")
        assert "register" in resolver.resolve(UNKNOWN).explain().as_text()

    # An ambiguity that no matcher caused keeps its own advice.
    weak = inexact(Match(id=world.other, score=0.5))
    with world.base.variant(capabilities=[*world.base.capabilities, weak]) as resolver:
        with pytest.raises(AmbiguousResolutionError) as raised:
            resolver.require_id(world.unclear)
        assert "model" not in (raised.value.hint or "")


def test_suggestion_without_a_score_is_a_failure(world):
    matcher = inexact(Match(id=world.other))
    result = ask(world.base, UNKNOWN, matcher)
    assert result.reasons == (ReasonCode.MATCHER_FAILED,)
    capabilities = [*world.base.capabilities, matcher]
    with world.base.variant(capabilities=capabilities) as resolver:
        for lookup in (resolver.entity, resolver.resolve_id):
            with pytest.raises(ResolutionError) as raised:
                lookup(UNKNOWN)
            assert raised.value.status is ERROR


def test_matcher_time_counts_towards_the_timeout(world):
    def slow(questions):
        time.sleep(0.3)
        return [[Match(id=world.other)] for _ in questions]

    matcher = Matcher("slow", slow, evidence="exact")
    capabilities = [*world.base.capabilities, matcher]
    with world.base.variant(capabilities=capabilities) as resolver:
        result = resolver.resolve(UNKNOWN, timeout=0.2)
        assert (result.status, result.reasons) == (ERROR, (ReasonCode.TIMEOUT,))
        assert resolver.resolve_id(UNKNOWN) == world.other


@pytest.mark.parametrize(
    "reference",
    [
        {"id": "co/{}"},
        {"name": "Quilpen {}"},
        {"code": ("reg", "9{}")},
        {"code": ("group", "all")},
    ],
)
def test_no_lookup_of_an_answer_starts_after_the_deadline(reference, monkeypatch):
    def matches(text):
        for n in range(20):
            ((kind, form),) = reference.items()
            value = (form[0], form[1].format(n)) if kind == "code" else form.format(n)
            yield Match(**{kind: value})

    matcher = Matcher(
        "register", lambda asked: [[*matches(q.text)] for q in asked], evidence="exact"
    )
    rows = [
        {"key": f"{n}", "name": f"Quilpen {n}", "reg": f"9{n}", "group": "all"}
        for n in range(20)
    ]
    with Resolver.from_records(
        rows,
        id="key",
        name="name",
        codes=["reg", "group"],
        namespace="co",
        cache=False,
        warm=False,
        capabilities=[DefaultMatching(), matcher],
    ) as resolver:
        assert len(ids(resolver.resolve("zzqx"))) > 1
        store = resolver.store_for_domain("custom")
        late = []
        deadline = None

        def slowly(method):
            def read(*args, **kwargs):
                if deadline is not None and time.monotonic() >= deadline:
                    late.append(method.__name__)
                time.sleep(0.02)
                return method(*args, **kwargs)

            return read

        for name in ("get_entity", "lookup_name_exact", "lookup_code"):
            monkeypatch.setattr(store, name, slowly(getattr(store, name)))
        deadline = time.monotonic() + 0.15
        result = resolver.resolve("wwqx", timeout=0.15)
    assert (result.status, result.reasons) == (ERROR, (ReasonCode.TIMEOUT,))
    # A lookup of several steps may finish the one that it has begun.
    assert len(late) <= 1


def test_cache_keeps_decisions_apart(world):
    calls = []
    text, owner = world.stored
    matcher = exact(Match(id=world.other), calls=calls)
    capabilities = [*world.base.capabilities, matcher]
    with world.base.variant(capabilities=capabilities) as resolver:
        # snap() resolves the same text without the matcher.
        assert resolver.snap(query=world.typo, candidates=[text]) == owner
        assert resolver.resolve(text).status is AMBIGUOUS
        assert resolver.snap(query=world.typo, candidates=[text]) == owner
        assert resolver.resolve(text).status is AMBIGUOUS
        assert len(calls) == 1
        assert world.base.resolve_id(text) == owner


def test_explain_names_the_matcher_without_asking_again(world):
    calls = []
    matcher = inexact(Match(id=world.other, score=0.97), name="org-model", calls=calls)
    capabilities = [*world.base.capabilities, matcher]
    with world.base.variant(capabilities=capabilities) as resolver:
        for text in (UNKNOWN, world.typo):
            calls.clear()
            for result in (resolver.resolve(text), resolver.resolve(text)):
                card = result.explain()
                listed = [card.winner] if card.winner else card.alternatives
                assert ("org-model", 0.97) in [
                    (source.name, source.score)
                    for candidate in listed
                    if candidate.entity_id == world.other
                    for source in candidate.sources
                ]
            assert calls == [[text]]
        restored = pickle.loads(pickle.dumps(result))
        assert restored.to_dict() == result.to_dict()


# Entry points


def test_every_lookup_method_uses_matchers(world):
    matcher = exact(Match(id=world.other))
    capabilities = [*world.base.capabilities, matcher]
    with (
        world.base.variant(capabilities=capabilities) as resolver,
        rk.override(resolver),
    ):
        name = resolver.entity(world.other).canonical_name
        assert resolver.resolve_id(UNKNOWN) == world.other
        assert resolver.require_id(UNKNOWN) == world.other
        assert resolver.resolve(UNKNOWN, to="name") == name
        assert resolver.resolve_detailed(UNKNOWN).result.entity_id == world.other
        assert resolver.resolve_explained(UNKNOWN).result.entity_id == world.other
        assert resolver.entity(UNKNOWN).entity_id == world.other
        assert resolver.to("name").resolve(UNKNOWN) == name
        assert rk.resolve_id(UNKNOWN) == world.other
        assert rk.resolve(UNKNOWN).entity_id == world.other


@pytest.mark.parametrize("filtered", [False, True])
def test_bulk_agrees_with_resolve(world, filtered):
    context = world.only if filtered else None
    texts = [
        world.stored[0],
        world.code[1],
        world.typo,
        world.shared[0],
        world.unclear,
        UNKNOWN,
        "",
        "n/a",
    ]
    for matcher in (
        exact(),
        exact(Match(id=world.other)),
        exact(Match(id="nowhere/1")),
        rejects(),
        inexact(Match(id=world.other, score=0.9)),
        inexact(Match(id=world.other, score=0.5)),
        exact(Match(id=world.other, score=1)),
    ):
        capabilities = [*world.base.capabilities, matcher]
        with world.base.variant(capabilities=capabilities) as resolver:
            rows = resolver.bulk(values=texts, context=context, on_error="null").source
            for text, row in zip(texts, rows, strict=True):
                assert same_decision(row, resolver.resolve(text, context=context))
                if row.is_resolved:
                    assert row.explain().entity_id == row.entity_id


def test_a_fingerprint_refuses_a_matcher(world):
    capabilities = [*world.base.capabilities, exact()]
    with world.base.variant(capabilities=capabilities) as resolver:
        for call in (resolver.fingerprint, resolver.snapshot):
            with pytest.raises(FingerprintError):
                call()


def test_profile_shows_matchers_and_thresholds():
    selection = [DefaultMatching(), ConfidenceThreshold(0.7), exact(), inexact()]
    with Resolver.from_records(
        ROWS, id="key", name="name", cache=False, warm=False, capabilities=selection
    ) as resolver:
        profile = resolver.profile
        domain = profile.for_domain("custom")
        assert domain.confidence_threshold == 0.7
        assert [(m.name, m.evidence, m.accept_from) for m in domain.matchers] == [
            ("register", "exact", None),
            ("model", "inexact", 0.8),
        ]
        assert profile.custom_matching.enabled
        with resolver.variant(capabilities=[DefaultMatching()]) as plain:
            assert not plain.profile.custom_matching.enabled


def test_names(world):
    text, owner = world.stored
    names = list(world.base.names())
    assert (text, owner) in names
    domain = "custom" if "co/" in owner else "geo"
    assert (text, owner) in list(world.base.names(domain=domain))
    if domain == "geo":
        assert owner not in {eid for _, eid in world.base.names(domain="org")}
        assert (text, owner) in list(world.base.names(domain=["geo", "org"]))
    with pytest.raises(UnknownDomainError):
        world.base.names(domain="nope")


def test_names_needs_an_open_resolver():
    resolver = Resolver.from_records(
        ROWS, id="key", name="name", cache=False, warm=False
    )
    resolver.close()
    with pytest.raises(RuntimeError):
        resolver.names()


# Declarations


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"id": "a/b", "name": "A"},
        {"id": ""},
        {"name": 3},
        {"code": "KEN"},
        {"code": ("iso3", "")},
        {"id": "a/b", "score": 1.1},
        {"id": "a/b", "score": float("nan")},
        {"id": "a/b", "score": True},
    ],
)
def test_invalid_match(fields):
    with pytest.raises(ValueError):
        Match(**fields)


@pytest.mark.parametrize(
    "fields",
    [
        {"evidence": "inexact"},
        {"evidence": "inexact", "accept_from": 2},
        {"evidence": "exact", "accept_from": 0.5},
        {"evidence": "certain"},
        {"evidence": "exact", "batch_size": 0},
        {"evidence": "exact", "version": ""},
        {"evidence": "exact", "name": " "},
    ],
)
def test_invalid_matcher(fields):
    with pytest.raises(ValueError):
        Matcher(**{"name": "m", "function": fixed(), **fields})


async def _coroutine(questions):
    await asyncio.sleep(0)
    return []


async def _generator(questions):
    yield []


class _AsyncCallable:
    async def __call__(self, questions):
        return []


@pytest.mark.parametrize(
    "function",
    [_coroutine, _generator, _AsyncCallable(), functools.partial(_coroutine)],
)
def test_async_function_is_refused_on_opening(function):
    matcher = Matcher("slow", function, evidence="exact")
    with pytest.raises(TypeError, match="async"):
        Resolver.from_records(
            ROWS,
            id="key",
            name="name",
            cache=False,
            capabilities=[DefaultMatching(), matcher],
        )


@pytest.mark.parametrize(
    "selection",
    [
        [exact()],
        [DefaultMatching(), exact(), exact()],
        [DefaultMatching(), exact(), inexact(name="register")],
        [DefaultMatching(), *[same := exact(), ForDomain("custom", [same])]],
    ],
)
def test_bad_selection_fails_on_opening(selection):
    with pytest.raises(ValueError):
        Resolver.from_records(
            ROWS, id="key", name="name", cache=False, capabilities=selection
        )


# The documented examples

GUIDE = Path(__file__).parents[2] / "docs/how-to/match-with-your-own-function.md"


def _embed(texts: list[str]) -> np.ndarray:
    """A stand-in for a model: a description lies midway between what it means."""
    meanings = {
        "the lender on H Street": ["World Bank"],
        "the regional lender": ["African Development Bank", "Asian Development Bank"],
    }

    def unit(vector: np.ndarray) -> np.ndarray:
        return vector / (np.linalg.norm(vector) or 1)

    def spell(name: str) -> np.ndarray:
        codes = [ord(char) % 256 for char in name]
        return unit(np.bincount(codes, minlength=256))

    return np.array(
        [unit(sum(map(spell, meanings.get(text, [text])))) for text in texts]
    )


class _Response:
    def __init__(self, rows: list[dict[str, str]]) -> None:
        self._rows = rows

    def raise_for_status(self) -> None:
        pass

    def json(self) -> list[dict[str, str]]:
        return self._rows


class _Client:
    """A stand-in for an HTTP client whose service knows two texts."""

    def __init__(self, *, base_url: str, timeout: float) -> None:
        pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def post(self, url: str, json: dict[str, list[str]]) -> _Response:
        assert url == "/lookup"
        known = {"KE-77-X": {"iso3": "KEN"}, "WB-1": {"name": "World Bank"}}
        return _Response(
            [{"query": name, **known.get(name, {})} for name in json["names"]]
        )


def test_the_guide_prints_what_it_says(monkeypatch, capsys):
    """Run the Python blocks of the guide in order, as a reader would."""
    for name, member in {
        "httpx": {"Client": _Client},
        "my_model": {"embed": _embed},
    }.items():
        module = ModuleType(name)
        vars(module).update(member)
        monkeypatch.setitem(sys.modules, name, module)

    text = GUIDE.read_text(encoding="utf-8")
    namespace: dict[str, object] = {}
    said = []
    for block in re.finditer(r"^```python\n(.*?)^```$", text, re.M | re.S):
        # The blank lines make a traceback point at the line in the guide.
        source = "\n" * text.count("\n", 0, block.start(1)) + block[1]
        exec(compile(source, str(GUIDE), "exec"), namespace)
        said += re.findall(r"^ *print\(.*\)  # (.*)$", source, re.M)

    assert {"registration", "register", "similar"} <= namespace.keys()
    assert capsys.readouterr().out.splitlines() == said


def _first_letters(records) -> Callable:
    """Index the names by the first letter of each word."""
    index = {
        "".join(word[0] for word in name.split()): entity_id
        for name, entity_id in records.names()
    }

    def function(questions: list[Question]) -> list[list[Match]]:
        return [
            [Match(id=index[q.text], score=0.9)] if q.text in index else []
            for q in questions
        ]

    return function


def test_a_function_made_from_the_records_of_each_resolver() -> None:
    letters = Matcher(
        "letters", FromRecords(_first_letters), evidence="inexact", accept_from=0.8
    )
    capabilities = [DefaultMatching(), letters]
    first = [{"id": "a", "name": "Aster Marine Holdings"}]
    second = [{"id": "b", "name": "Aster Mountain Homes"}]
    for records, expected in ((first, "custom/a"), (second, "custom/b")):
        with (
            Resolver.from_records(
                records, name="name", id="id", capabilities=capabilities
            ) as resolver,
            resolver.variant(capabilities=resolver.capabilities) as again,
        ):
            assert resolver.resolve("AMH").entity_id == expected
            assert again.resolve("AMH").entity_id == expected


def test_a_function_is_made_from_the_domains_of_its_matcher() -> None:
    seen = []

    def build(records) -> Callable:
        seen.append({entity.entity_type for entity in records.entities()})
        return lambda questions: [[] for _ in questions]

    matcher = Matcher("countries", FromRecords(build), evidence="exact")
    with Resolver.from_modules(
        module_ids=["geo.countries", "org.lenders"],
        capabilities=[DefaultMatching(), ForDomain("geo", [matcher])],
    ):
        pass
    assert len(seen) == 1
    assert "geo.country" in seen[0]
    assert not any(kind.startswith("org.") for kind in seen[0])


@pytest.mark.parametrize("build", [lambda records: None, lambda records: _asked_later])
def test_records_must_give_an_ordinary_function(build) -> None:
    matcher = Matcher("wrong", FromRecords(build), evidence="exact")
    with pytest.raises(TypeError, match="wrong"):
        Resolver.from_records(
            [{"id": "a", "name": "Aster"}],
            name="name",
            id="id",
            capabilities=[DefaultMatching(), matcher],
        )


async def _asked_later(questions: list[Question]) -> list[list[Match]]:
    return [[] for _ in questions]
