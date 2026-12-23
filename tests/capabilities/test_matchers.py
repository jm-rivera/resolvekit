"""Custom matchers in resolve(), within one domain and across two."""

import asyncio
import functools
import logging
import pickle
import time
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pytest
from pydantic import ValidationError

import resolvekit as rk
from resolvekit import Resolver
from resolvekit.capabilities import (
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FuzzyMatching,
    Match,
    Matcher,
    PreferTypes,
)
from resolvekit.core.api.resolver_spec import ResolverSpec
from resolvekit.core.errors import UnknownCodeSystemError, UnknownDomainError
from resolvekit.core.errors_base import FingerprintError
from resolvekit.core.model import MatchTier, ReasonCode, ResolutionStatus
from resolvekit.core.model.bulk_result import BulkResult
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


@pytest.fixture(scope="module", params=["one", "two", "two-auto"])
def world(request):
    """One custom domain, or geo and org with explicit or automatic routing.

    ``other`` and ``third`` are in the second domain where there is one. ``only``
    is a filter that ``stored`` passes and ``other`` does not.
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
        )
    else:
        base = Resolver.auto(
            domains=["geo", "org"],
            warm=False,
            routing_mode="explicit" if request.param == "two" else "auto",
        )
        case = World(
            base,
            stored=("France", "country/FRA"),
            typo="Frnace",
            other="dc/s/WorldBank",
            third="AfricanDevelopmentBank",
            shared=("European Union", {"EuropeanUnion", "European_Union"}),
            unclear="Development Bank",
            code=("iso3", "FRA"),
            only={"entity_types": frozenset({"geo.country"})},
        )
    with base:
        yield case


UNKNOWN = "zzqx unknown"


def fixed(*matches: Match, calls: list[list[str]] | None = None) -> Callable:
    """A function that gives every text the same matches."""

    def answer(texts: list[str]) -> dict[str, list[Match]]:
        if calls is not None:
            calls.append(texts)
        return {text: list(matches) for text in texts}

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


# ---------------------------------------------------------------------------
# How answers combine: exact answers
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# How answers combine: suggestions
# ---------------------------------------------------------------------------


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
    found = Match(id=world.other, score=0.9)
    assert ask(world.base, UNKNOWN, inexact(missing, found)).status is AMBIGUOUS
    assert ask(world.base, world.typo, inexact(missing)).status is AMBIGUOUS


# ---------------------------------------------------------------------------
# Which texts are sent
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------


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


@pytest.mark.parametrize("routing_mode", ["explicit", "auto"])
def test_a_country_comes_before_an_agency_named_after_it(routing_mode):
    agency = "org/oecd:agency:CYP:1"
    with Resolver.auto(
        domains=["geo", "org"], warm=False, routing_mode=routing_mode
    ) as base:
        assert ("Cyprus", agency) in list(base.names(domain="org"))
        assert ask(base, UNKNOWN, exact(Match(name="Cyprus"))).entity_id == (
            "country/CYP"
        )
        # The agency does not stand in for a country that the context rules out.
        result = ask(
            base, UNKNOWN, exact(Match(name="Cyprus")), context={"country": "CYP"}
        )
        assert result.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)
        # The agency owns the name too, so naming it by ID settles the text.
        assert ask(base, "Cyprus", exact(Match(id=agency))).entity_id == agency


def test_scope_of_a_matcher():
    calls = []
    matcher = exact(Match(code=("iso3", "KEN")), calls=calls)
    with Resolver.auto(
        domains=["geo", "org"], warm=False, routing_mode="explicit"
    ) as base:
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


# ---------------------------------------------------------------------------
# Policies, review and crosswalks
# ---------------------------------------------------------------------------


def test_min_tier_never_admits_a_suggestion(world):
    match = Match(id=world.other, score=1)
    for min_tier in ("fts", "acronym", "exact"):
        for text in (UNKNOWN, world.typo):
            result = ask(world.base, text, inexact(match), min_tier=min_tier)
            assert (result.status, ids(result)) == (NO_MATCH, [])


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


# ---------------------------------------------------------------------------
# Failure, time, cache and explanation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "function",
    [
        _broken,
        lambda texts: None,
        lambda texts: {"other text": []},
        lambda texts: {text: [Match(id="co/A17", score=0.4)] for text in texts},
        lambda texts: {text: ["co/A17"] for text in texts},
        lambda texts: {text: Match(id="co/A17") for text in texts},
        lambda texts: (_ for _ in ()).throw(TimeoutError("client")),
    ],
)
def test_failed_call_is_an_error_and_is_not_cached(world, function, caplog):
    calls = []

    def flaky(texts):
        calls.append(texts)
        if len(calls) == 1:
            return function(texts)
        return {text: [Match(id=world.other)] for text in texts}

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


def test_suggestion_without_a_score_is_a_failure(world):
    result = ask(world.base, UNKNOWN, inexact(Match(id=world.other)))
    assert result.reasons == (ReasonCode.MATCHER_FAILED,)


def test_matcher_time_counts_towards_the_timeout(world):
    def slow(texts):
        time.sleep(0.3)
        return {text: [Match(id=world.other)] for text in texts}

    matcher = Matcher("slow", slow, evidence="exact")
    capabilities = [*world.base.capabilities, matcher]
    with world.base.variant(capabilities=capabilities) as resolver:
        result = resolver.resolve(UNKNOWN, timeout=0.2)
        assert (result.status, result.reasons) == (ERROR, (ReasonCode.TIMEOUT,))
        assert resolver.resolve_id(UNKNOWN) == world.other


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


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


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


def test_a_saved_selection_refuses_a_matcher():
    for selection in ([DefaultMatching(), exact()], [ForDomain("geo", [exact()])]):
        with pytest.raises((ValidationError, ValueError), match="register"):
            ResolverSpec(source="auto", capabilities=selection)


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


# ---------------------------------------------------------------------------
# Declarations
# ---------------------------------------------------------------------------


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


async def _coroutine(texts):
    await asyncio.sleep(0)
    return {}


async def _generator(texts):
    yield {}


class _AsyncCallable:
    async def __call__(self, texts):
        return {}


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


# ---------------------------------------------------------------------------
# The documented examples
# ---------------------------------------------------------------------------


def _embed(texts: list[str]) -> np.ndarray:
    """A stand-in for a model: the lender on H Street is the World Bank."""
    meaning = {"the lender on H Street": "World Bank"}
    vectors = np.zeros((len(texts), 256))
    for row, text in enumerate(texts):
        for char in meaning.get(text, text):
            vectors[row, ord(char) % 256] += 1
    lengths = np.linalg.norm(vectors, axis=1, keepdims=True)
    return vectors / np.where(lengths, lengths, 1)


def test_embedding_example():
    base = Resolver.auto(domains=["org"], warm=False)
    rows = list(base.names(domain="org"))
    index = _embed([name for name, _ in rows])

    def similar(texts: list[str]) -> dict[str, list[Match]]:
        found = {}
        for text, scores in zip(texts, _embed(texts) @ index.T, strict=True):
            best = int(scores.argmax())
            score = min(max(float(scores[best]), 0.0), 1.0)
            found[text] = [Match(id=rows[best][1], score=score)]
        return found

    embeddings = Matcher(
        "org-embeddings",
        similar,
        evidence="inexact",
        accept_from=0.82,
        batch_size=256,
        version="model-3/2026-12",
    )
    with base, base.variant(capabilities=[*base.capabilities, embeddings]) as resolver:
        result = resolver.resolve("the lender on H Street")
        assert result.match_tier is MatchTier.SUGGESTED
        assert result.entity_id == base.resolve_id("World Bank")


class _Response:
    def __init__(self, rows: list[dict[str, str]]) -> None:
        self._rows = rows

    def raise_for_status(self) -> None:
        pass

    def json(self) -> list[dict[str, str]]:
        return self._rows


class _Client:
    """A stand-in for an HTTP client whose service knows two texts."""

    def post(self, url: str, json: dict[str, list[str]]) -> _Response:
        assert url == "/lookup"
        known = {"KE-77-X": {"iso3": "KEN"}, "WB-1": {"name": "World Bank"}}
        return _Response(
            [{"query": name, **known.get(name, {})} for name in json["names"]]
        )


def test_register_example():
    client = _Client()

    def register(texts: list[str]) -> dict[str, list[Match]]:
        response = client.post("/lookup", json={"names": texts})
        response.raise_for_status()
        found = {}
        for row in response.json():
            if row.get("iso3"):
                found[row["query"]] = [Match(code=("iso3", row["iso3"]))]
            elif row.get("name"):
                found[row["query"]] = [Match(name=row["name"])]
        return found

    with Resolver.auto(
        domains=["geo", "org"],
        capabilities=[
            DefaultMatching(),
            Matcher("register", register, evidence="exact"),
        ],
    ) as resolver:
        assert resolver.resolve_id("KE-77-X") == "country/KEN"
        assert resolver.resolve_id("WB-1") == "dc/s/WorldBank"
        assert resolver.resolve_id(UNKNOWN) is None


def test_rule_example():
    def registration(texts: list[str]) -> dict[str, list[Match]]:
        return {
            t: [Match(code=("reg", t[4:]))]
            for t in texts
            if t.lower().startswith("reg:")
        }

    with Resolver.from_records(
        [{"key": "A17", "name": "Aster Marine", "reg": "777"}],
        name="name",
        id="key",
        codes=["reg"],
        cache=False,
        capabilities=[
            DefaultMatching(),
            Matcher("registration", registration, evidence="exact", version="1"),
        ],
    ) as resolver:
        assert resolver.resolve_id("reg:777") == "custom/A17"
        assert ExactMatching() not in resolver.capabilities
