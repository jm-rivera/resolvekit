"""Custom capabilities in resolve(), within one domain and across two."""

import asyncio
import logging
import pickle
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Self, get_type_hints
from zlib import crc32

import numpy as np
import pandas as pd
import pytest

import resolvekit as rk
from resolvekit import Resolver, ResolverSpec
from resolvekit._core.errors import (
    AmbiguousResolutionError,
    ResolutionError,
    ResolutionTimeoutError,
    UnknownDomainError,
)
from resolvekit._core.errors_base import FingerprintError
from resolvekit._core.model import (
    MatchTier,
    ReasonCode,
    ResolutionContext,
    ResolutionStatus,
)
from resolvekit._core.model.bulk_result import BulkResult
from resolvekit._core.model.capability_answers import Answer, RowAnswers
from resolvekit.capabilities import (
    Candidate,
    Capability,
    DefaultMatching,
    Fail,
    ForDomain,
    FuzzyMatching,
    Match,
    PreferTypes,
    Question,
    Reject,
)
from resolvekit.specs import Column, RecordSource
from tests.capabilities.helpers import Exact, Inexact, fixed, near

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
            other="undata-geo/G00700300",
            third="org/oecd:provider:913",
            shared=("Palestinian Authority", {"country/PSE", "org/oecd:provider:551"}),
            unclear="Central American Bank",
            code=("iso3", "FRA"),
            only={"entity_types": frozenset({"geo.country"})},
            tie=(
                "Palestinian Authority",
                {
                    "geo.country": "country/PSE",
                    "org.institution": "org/oecd:provider:551",
                },
            ),
        )
    with base:
        yield case


UNKNOWN = "zzqx unknown"


# A name whose first 11 letters are a name too.
LONG = "Long Prefix Shipping"


def exact(
    match: Match | None = None, name="register", *, calls=None, **fields
) -> Exact:
    return Exact(name, fixed(match, calls), **fields)


def inexact(*candidates: Candidate, name="model", calls=None) -> Inexact:
    return Inexact(name, fixed(candidates, calls))


def ask(base: Resolver, text: str, *capabilities: Capability, **kwargs):
    with base.variant(capabilities=[*base.capabilities, *capabilities]) as resolver:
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
        assert result.score == 0.95
        assert result.reasons == (ReasonCode.CAPABILITY_MATCH,)
        assert result.match_tier is MatchTier.EXACT_CODE
        assert not result.is_spelling_correction
        assert ids(result)[0] == world.other
    assert world.base.resolve_id(world.typo) == world.stored[1]


def test_exact_answer_that_owns_the_stored_text(world):
    text, owners = world.shared
    for owner in owners:
        result = ask(world.base, text, exact(Match(id=owner)))
        assert (result.status, result.entity_id) == (RESOLVED, owner)
        assert result.reasons == (ReasonCode.CAPABILITY_MATCH,)


def test_exact_answer_that_agrees_with_the_built_in_match(world):
    texts = [world.stored[0], world.code[1], world.typo]
    for text in texts:
        built = world.base.resolve(text)
        agrees = exact(Match(id=built.entity_id))
        result = ask(world.base, text, agrees, min_tier="exact")
        assert (result.status, result.entity_id) == (RESOLVED, built.entity_id)
        assert result.score == max(0.95, built.score)
        assert result.candidates[0].score == result.score
        assert result.match_tier is MatchTier.EXACT_CODE
        assert result.reasons == (ReasonCode.CAPABILITY_MATCH,)
        assert not result.is_spelling_correction
    if world.code[0] == "iso3":
        assert max(world.base.resolve(text).score for text in texts) > 0.95


def test_exact_answer_for_text_that_belongs_to_another_entity(world):
    text, owner = world.stored
    for stored in (text, world.code[1]):
        result = ask(world.base, stored, exact(Match(id=world.other)))
        assert (result.status, result.entity_id) == (AMBIGUOUS, None)
        assert set(ids(result)[:2]) == {owner, world.other}
        assert result.reasons == (ReasonCode.CAPABILITY_CONFLICT,)

    text, owners = world.shared
    result = ask(world.base, text, exact(Match(id=world.third)))
    assert result.status is AMBIGUOUS
    assert {*owners, world.third} <= set(ids(result))


def test_several_exact_answers_for_different_entities(world):
    capabilities = [
        exact(Match(id=entity_id), name=f"m{i}")
        for i, entity_id in enumerate([world.other, world.third])
    ]
    result = ask(world.base, UNKNOWN, *capabilities)
    assert result.status is AMBIGUOUS
    assert set(ids(result)) == {world.other, world.third}
    assert result.reasons == (ReasonCode.CAPABILITY_CONFLICT,)
    # An owner among them does not outrank the other answer.
    text, owner = world.stored
    owned = exact(Match(id=owner), name="owner")
    result = ask(world.base, text, owned, exact(Match(id=world.other)))
    assert result.status is AMBIGUOUS


def test_exact_answer_in_no_loaded_domain(world):
    missing = exact(Match(id="nowhere/1"))
    result = ask(world.base, UNKNOWN, missing)
    assert result.status is NO_MATCH
    assert result.reasons == (ReasonCode.CAPABILITY_UNKNOWN_ENTITY,)

    # The built-in guess becomes a candidate.
    result = ask(world.base, world.typo, missing)
    assert (result.status, result.entity_id) == (NO_MATCH, None)
    assert world.stored[1] in ids(result)
    assert result.reasons == (ReasonCode.CAPABILITY_UNKNOWN_ENTITY,)


def test_exact_answer_in_no_loaded_domain_against_other_evidence(world):
    text, owner = world.stored
    result = ask(world.base, text, exact(Match(id="nowhere/1")))
    assert (result.status, ids(result)[0]) == (AMBIGUOUS, owner)
    assert result.reasons == (ReasonCode.CAPABILITY_CONFLICT,)

    both = exact(Match(id="nowhere/1")), exact(Match(id=world.other), name="other")
    result = ask(world.base, UNKNOWN, *both)
    assert (result.status, ids(result)) == (AMBIGUOUS, [world.other])


def test_exact_answer_that_the_filters_exclude(world):
    capability = exact(Match(id=world.other))
    with world.base.variant(
        capabilities=[*world.base.capabilities, capability]
    ) as resolver:
        # The second answer comes from the cache.
        for _ in range(2):
            result = resolver.resolve(UNKNOWN, context=world.only)
            assert result.status is NO_MATCH
            assert result.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)
            [rule] = result.explain().applied_rules
            assert "type_constraint" in rule
            assert capability.name in rule
    # A spelling correction is no reason to ignore a certain answer.
    result = ask(world.base, world.typo, capability, context=world.only)
    assert result.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)

    text = world.stored[0]
    result = ask(world.base, text, capability, context=world.only)
    assert same_decision(result, world.base.resolve(text, context=world.only))
    assert result.is_resolved


def test_suggestion_that_the_filters_exclude(world):
    away = near(0.9, id=world.other)
    selection = [*world.base.capabilities, inexact(away)]
    with world.base.variant(capabilities=selection) as resolver:
        result = resolver.resolve(UNKNOWN, context=world.only)
        assert result.status is NO_MATCH
        assert result.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)
        [rule] = result.explain().applied_rules
        assert "type_constraint" in rule

    # The built-in match stands, and so does a suggestion that passes.
    result = ask(world.base, world.typo, inexact(away), context=world.only)
    assert result.entity_id == world.stored[1]
    good = near(0.85, id=world.stored[1])
    result = ask(world.base, UNKNOWN, inexact(away, good), context=world.only)
    assert result.entity_id == world.stored[1]
    # Below its threshold, the excluded suggestion says nothing.
    weak = inexact(near(0.5, id=world.other))
    result = ask(world.base, UNKNOWN, weak, context=world.only)
    built = world.base.resolve(UNKNOWN, context=world.only)
    assert result.reasons == built.reasons


def rejects(name="blocklist", **fields) -> Exact:
    return Exact(name, fixed(Reject()), **fields)


def test_a_rejected_text_has_no_match(world):
    calls = []
    guess = inexact(near(0.9, id=world.other), calls=calls)
    selection = [*world.base.capabilities, rejects(), guess]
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
                assert result.reasons == (ReasonCode.CAPABILITY_REJECTED,)
                [row] = resolver.bulk(values=[text], **options).source
                assert same_decision(row, result)
        assert calls == []

        result = resolver.resolve(world.stored[0])
        # The entity that the text would have matched is still in view.
        assert ids(result)[0] == world.stored[1]
        card = result.explain(verbosity="full")
        assert card.status is NO_MATCH
        assert "blocklist: rejected" in card.as_text()
        [event] = [e for e in card.trace_events if e["source"] == "capabilities"]
        assert event["data"]["reasons"] == ["capability_rejected"]
        assert event["data"]["rejected_by"] == ["blocklist"]
        with pytest.raises(ResolutionError) as raised:
            resolver.require_id(world.stored[0])
        assert "blocklist" in (raised.value.hint or "")


def test_a_rejection_against_another_exact_answer(world):
    text, owner = world.stored
    for typed in (text, UNKNOWN):
        for named in (owner, world.other):
            for capabilities in (
                [rejects(), exact(Match(id=named))],
                [exact(Match(id=named)), rejects()],
            ):
                result = ask(world.base, typed, *capabilities, prefer_types="company")
                assert (result.status, result.entity_id) == (AMBIGUOUS, None)
                assert result.reasons == (ReasonCode.CAPABILITY_CONFLICT,)
                assert named in ids(result)
    # The other answer cannot be the result, so nothing contradicts the rejection.
    away = exact(Match(id=world.other))
    result = ask(world.base, UNKNOWN, rejects(), away, context=world.only)
    assert result.reasons == (ReasonCode.CAPABILITY_REJECTED,)
    # An answer outside the loaded data leaves nothing to choose from.
    result = ask(world.base, UNKNOWN, rejects(), exact(Match(id="nowhere/1")))
    assert result.reasons == (ReasonCode.CAPABILITY_UNKNOWN_ENTITY,)


def test_a_rejection_counts_only_in_the_domains_of_the_capability():
    with Resolver.auto(domains=["geo", "org"], warm=False) as base:
        in_org = ForDomain("org", [rejects()])
        tied = "Palestinian Authority"
        assert base.resolve(tied).status is AMBIGUOUS
        result = ask(base, tied, in_org)
        assert result.entity_id == base.resolve_id(tied, domain="geo")
        assert ask(base, "France", in_org).entity_id == "country/FRA"
        result = ask(base, "World Bank", in_org)
        assert result.reasons == (ReasonCode.CAPABILITY_REJECTED,)
        # An answer in another domain does not contradict the rejection.
        kenya, bank = Match(id="country/KEN"), Match(id="undata-geo/G00700300")
        assert ask(base, UNKNOWN, in_org, exact(kenya)).entity_id == kenya.id
        result = ask(base, UNKNOWN, in_org, exact(bank))
        assert result.reasons == (ReasonCode.CAPABILITY_CONFLICT,)

        # An inexact capability is asked about the other domain, and only about it.
        calls = []

        def guess(match, text, *capabilities):
            asked = []

            def suggest(questions):
                asked.extend(question.domains for question in questions)
                return [[match] for _ in questions]

            model = Inexact("model", suggest)
            result = ask(base, text, *capabilities, model)
            calls.append(asked)
            return result

        kenyan = near(0.85, id="country/KEN")
        for text in (UNKNOWN, "World Bank"):
            result = guess(kenyan, text, in_org)
            assert (result.entity_id, calls[-1]) == ("country/KEN", [{"geo"}])
            assert result.match_tier is MatchTier.SUGGESTED
            assert "undata-geo/G00700300" not in ids(result)
        selection = [*base.capabilities, in_org, inexact(kenyan)]
        with base.variant(capabilities=selection) as resolver:
            card = resolver.resolve("World Bank").explain()
            assert card.entity_id == "country/KEN"
            assert "blocklist: rejected" in card.as_text()
        # The text is stored in the open domain, so there is nothing to suggest.
        assert guess(kenyan, "France", in_org).entity_id == "country/FRA"
        assert calls[-1] == []
        for match in (
            near(0.85, id="undata-geo/G00700300"),
            near(0.5, id="country/KEN"),
        ):
            result = guess(match, "World Bank", in_org)
            assert result.reasons == (ReasonCode.CAPABILITY_REJECTED,)
            # What the text would have matched is still in view.
            assert ids(result)[0] == "undata-geo/G00700300"
        assert ids(result)[-1] == "country/KEN"


def test_an_owner_in_a_rejected_domain_is_a_candidate_only_of_no_match():
    bank = Match(id="undata-geo/G00700300")
    with Resolver.auto(domains=["geo", "org"], warm=False) as base:
        in_geo = ForDomain("geo", [rejects()])
        result = ask(base, "Georgia", in_geo)
        assert result.reasons == (ReasonCode.CAPABILITY_REJECTED,)
        assert ids(result)[0] == "country/GEO"
        # It is no rival of another answer.
        assert ask(base, "Jersey", in_geo, exact(bank)).entity_id == bank.id
        everywhere = ask(base, "Jersey", rejects(), exact(bank))
        assert (everywhere.status, ids(everywhere)) == (AMBIGUOUS, [bank.id])
        unknown = ask(base, "Jersey", in_geo, exact(Match(id="nowhere/1")))
        assert unknown.reasons == (ReasonCode.CAPABILITY_UNKNOWN_ENTITY,)


def test_many_owners_in_one_domain_hide_no_rival_in_another():
    many = [{"key": str(n), "name": "Twin"} for n in range(12)]
    recipe = ResolverSpec(
        sources=[
            RecordSource(domain, domain=domain, name="name", id="key", cache=False)
            for domain in ("a", "b")
        ]
    )
    with Resolver.from_spec(recipe, inputs={"a": many, "b": many[:1]}) as base:
        unknown = exact(Match(id="nowhere/1"))
        result = ask(base, "Twin", ForDomain("a", [rejects()]), unknown)
        assert (result.status, ids(result)) == (AMBIGUOUS, ["b/0"])
        named = ForDomain("a", [exact(Match(name="Twin"))])
        assert "b/0" in ids(ask(base, "Twin", named))


def test_the_hints_of_a_question_can_be_read():
    assert get_type_hints(Question)["context"] is ResolutionContext


def test_a_question_holds_the_context_and_the_domains_of_its_row(world):
    asked = []

    def record(questions):
        asked.extend(questions)
        return [None for _ in questions]

    capability = Exact("register", record)
    domain = world.base.domains[0]
    ask(
        world.base,
        UNKNOWN,
        capability,
        context={"entity_types": {"geo.country"}},
        domain=domain,
    )
    ask(world.base, UNKNOWN, ForDomain(domain, [capability]))
    ask(world.base, UNKNOWN, capability)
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


@pytest.mark.parametrize(("given", "score"), [(0.8, 0.8), (0.97, 0.89)])
def test_one_suggestion_when_nothing_else_matches(world, given, score):
    result = ask(world.base, UNKNOWN, inexact(near(given, id=world.other)))
    assert (result.status, result.entity_id) == (RESOLVED, world.other)
    assert result.score == score
    assert result.match_tier is MatchTier.SUGGESTED
    assert result.reasons == (ReasonCode.CAPABILITY_SUGGESTION,)
    assert not result.is_spelling_correction


def test_suggestion_for_the_built_in_match(world):
    built = world.base.resolve(world.typo)
    match = near(0.99, id=world.stored[1])
    result = ask(world.base, world.typo, inexact(match))
    assert built.is_resolved
    assert same_decision(result, built)


def test_suggestion_when_the_built_in_result_is_ambiguous(world):
    built = world.base.resolve(world.unclear)
    assert built.status is AMBIGUOUS
    result = ask(world.base, world.unclear, inexact(near(0.99, id=world.stored[1])))
    assert (result.status, result.reasons) == (AMBIGUOUS, built.reasons)
    assert world.stored[1] in ids(result)
    assert set(ids(result)) >= set(ids(built)[:5])


def test_several_capabilities_suggest_one_entity(world):
    result = ask(
        world.base,
        UNKNOWN,
        # The highest score misses its own threshold, so it does not count.
        inexact(near(0.88, id=world.other, accept_from=0.95), name="strict"),
        inexact(near(0.6, id=world.other, accept_from=0.5), name="low"),
        inexact(near(0.7, id=world.other, accept_from=0.5), name="mid"),
    )
    assert (result.entity_id, result.score) == (world.other, 0.7)


def test_two_suggested_entities(world):
    capability = inexact(near(0.9, id=world.other), near(0.85, id=world.third))
    result = ask(world.base, UNKNOWN, capability)
    assert result.status is AMBIGUOUS
    assert ids(result) == [world.other, world.third]
    assert result.reasons == (ReasonCode.CAPABILITY_CONFLICT,)

    # The conflict leaves out the guesses that built-in matching rejected.
    guess = "Cobalt Fary Noth" if "co/" in world.other else "tie"
    built = world.base.resolve(guess)
    assert built.status is NO_MATCH
    assert built.candidates
    result = ask(world.base, guess, capability)
    assert ids(result) == [world.other, world.third]


def test_suggestion_for_another_entity_than_the_built_in_match(world):
    result = ask(world.base, world.typo, inexact(near(0.9, id=world.other)))
    assert (result.status, result.entity_id) == (AMBIGUOUS, None)
    assert ids(result)[:2] == [world.stored[1], world.other]
    assert result.reasons == (ReasonCode.CAPABILITY_CONFLICT,)


def test_suggestion_below_its_threshold(world):
    weak = inexact(near(0.79, id=world.other, accept_from=0.8))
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
    named = Match(id=world.other) if make is exact else near(0.9, id=world.other)
    capability = make(named)
    capabilities = [*world.base.capabilities, capability]
    with world.base.variant(capabilities=capabilities) as resolver:
        for domain in resolver.domains:
            for source in resolver._runner._runners[domain]._sources:
                if source.tier is MatchTier.FUZZY or source.tier is MatchTier.FTS:
                    monkeypatch.setattr(source, "generate", _broken)
        result = resolver.resolve(UNKNOWN)
    assert (result.status, result.entity_id) == (ERROR, None)


@pytest.mark.parametrize("method", ["stored_text", "packs_in_scope", "find_name"])
def test_a_storage_fault_around_a_capability_is_the_cause(world, method, monkeypatch):
    capability = (
        inexact(near(0.9, id=world.other))
        if method == "stored_text"
        else exact(Match(name=world.stored[0]))
    )
    capabilities = [*world.base.capabilities, capability]
    with world.base.variant(capabilities=capabilities) as resolver:
        monkeypatch.setattr(resolver._runner, method, _broken)
        with pytest.raises(ResolutionError) as raised:
            resolver.resolve_id(UNKNOWN)
    assert isinstance(raised.value.__cause__, OSError)


def test_a_storage_fault_in_a_domain_is_the_cause_beside_a_capability(
    world, monkeypatch
):
    capabilities = [*world.base.capabilities, exact(Match(name=world.stored[0]))]
    with world.base.variant(capabilities=capabilities) as resolver:
        for store in resolver._runner._stores.values():
            monkeypatch.setattr(store, "lookup_name_exact", _broken)
        with pytest.raises(ResolutionError) as raised:
            resolver.resolve_id(UNKNOWN)
    assert isinstance(raised.value.__cause__, OSError)


def _broken(*_args, **_kwargs):
    raise OSError("disk")


def test_unknown_suggestion_is_never_dropped_silently(world):
    missing = near(0.9, id="nowhere/1")
    result = ask(world.base, UNKNOWN, inexact(missing))
    assert result.status is NO_MATCH
    assert result.reasons == (ReasonCode.CAPABILITY_UNKNOWN_ENTITY,)
    # A weaker suggestion stays in view.
    weak = near(0.5, id=world.other)
    result = ask(world.base, UNKNOWN, inexact(missing, weak))
    assert result.reasons == (ReasonCode.CAPABILITY_UNKNOWN_ENTITY,)
    assert ids(result) == [world.other]
    found = near(0.9, id=world.other)
    assert ask(world.base, UNKNOWN, inexact(missing, found)).status is AMBIGUOUS
    assert ask(world.base, world.typo, inexact(missing)).status is AMBIGUOUS


# Which texts are sent


def test_who_is_asked(world):
    first, second = [], []
    capabilities = [
        exact(calls=first),
        inexact(near(0.9, id=world.other), calls=second),
    ]
    capabilities = [*world.base.capabilities, *capabilities]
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
            == world.stored[0]
        )

        resolver.suggest(world.stored[0][:4])
        assert first == []
        assert len(second) == 2


def test_capabilities_without_an_answer_change_nothing(world):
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
        inexact(near(1, id=world.third), calls=calls),
        exact(Match(id=world.other)),
    )
    assert (result.entity_id, calls) == (world.other, [])


def test_text_is_stored_only_within_the_filters(world):
    text, owner = world.stored
    calls = []
    away = near(0.9, id=world.other)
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


def test_a_name_from_a_capability_is_not_cut():
    # The first 11 letters of the longer name are the name of another entity.
    rows = [
        {"key": "short", "name": LONG[:11]},
        {"key": "long", "name": LONG},
    ]
    capability = exact(Match(name=LONG))
    with Resolver.from_records(
        rows,
        id="key",
        name="name",
        cache=False,
        warm=False,
        max_query_length=11,
        capabilities=[DefaultMatching(), capability],
    ) as resolver:
        assert resolver.resolve_id("zzqx") == "custom/long"
        assert resolver.bulk(values=["zzqx"])[0].entity_id == "custom/long"


def test_without_exact_matching_no_text_is_stored():
    calls = []
    capability = inexact(near(0.9, name="Beetle Tools"), calls=calls)
    with Resolver.from_records(
        ROWS,
        id="key",
        name="name",
        cache=False,
        warm=False,
        capabilities=[FuzzyMatching(), capability],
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
    assert result.reasons == (ReasonCode.CAPABILITY_UNKNOWN_ENTITY,)
    with world.base.variant(
        capabilities=[exact(Match(code=(system.upper() + "_", value)))]
    ) as resolver:
        result = resolver.resolve(UNKNOWN)
        assert result.reasons == (ReasonCode.CAPABILITY_FAILED,)
        # The failure names the code system that was probably meant.
        assert repr(system) in str(result.explain())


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
                assert result.reasons == (ReasonCode.CAPABILITY_MATCH,)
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

        guess = inexact(near(0.85, name=text))
        result = ask(world.base, UNKNOWN, guess, prefer_types=kinds[0])
        assert result.entity_id == owners[kinds[0]]

    # A suggestion meets the built-in match that the preference chose.
    own, rival = owners.values()
    guess = near(0.85, id=rival)
    answer = Answer("model", frozenset(world.base.domains), guess, True, guess.score)
    selection = [*world.base.capabilities, PreferTypes(kinds[0]), inexact()]
    with world.base.variant(capabilities=selection) as resolver:
        built = world.base.resolve(text)
        assert built.status is AMBIGUOUS
        result = resolver._resolve_one(
            text,
            context=None,
            capability_answers=RowAnswers(answers=(answer,)),
            built=built,
        )
        assert result.reasons == (ReasonCode.CAPABILITY_CONFLICT,)
        assert ids(result) == [own, rival]
        card = result.explain()
        assert (card.status, card.applied_rules) == (AMBIGUOUS, [])

    # Two answers differ, whatever the preference says.
    apart = [exact(Match(id=owner), name=kind) for kind, owner in owners.items()]
    result = ask(world.base, UNKNOWN, *apart, prefer_types=kinds[0])
    assert result.reasons == (ReasonCode.CAPABILITY_CONFLICT,)
    # The text belongs to one owner, and the preference picks the other.
    text = world.base.entity(owners[kinds[0]]).codes_dict.get("reg")
    if text is not None:
        result = ask(world.base, text, exact(named), prefer_types=kinds[1])
        assert result.reasons == (ReasonCode.CAPABILITY_CONFLICT,)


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


def test_scope_of_a_capability():
    calls = []
    capability = exact(Match(code=("iso3", "KEN")), calls=calls)
    with Resolver.auto(domains=["geo", "org"], warm=False) as base:
        for scope, entity_id in (("geo", "country/KEN"), ("org", None)):
            selection = [*base.capabilities, ForDomain(scope, [capability])]
            with base.variant(capabilities=selection) as resolver:
                assert resolver.resolve(UNKNOWN).entity_id == entity_id
                calls.clear()
                away = "org" if scope == "geo" else "geo"
                assert resolver.resolve(UNKNOWN, domain=away).status is NO_MATCH
                # The domain "org" has no country, but holds bodies with geo IDs, so
                # the capability of "geo" can still have an answer.
                assert calls == ([[UNKNOWN]] if away == "org" else [])
                assert [
                    [m.name for m in resolver.profile.for_domain(d).custom]
                    for d in (scope, away)
                ] == [["register"], []]

        # One object in both domains is asked once.
        both = [ForDomain(domain, [capability]) for domain in ("geo", "org")]
        with base.variant(capabilities=[*base.capabilities, *both]) as resolver:
            assert resolver.resolve_id(UNKNOWN) == "country/KEN"
        assert len(calls) == 1


@pytest.fixture(scope="module")
def bundled():
    with Resolver.auto(domains=["geo", "org"], warm=False) as resolver:
        yield resolver


@pytest.mark.parametrize(
    "said",
    [
        exact(Match(id="country/FRA")),
        exact(Match(id="country/FRA"), overrides_stored=True),
        exact(Match(id="none/1")),
        inexact(near(0.89, id="country/FRA")),
    ],
)
def test_org_ignores_what_geo_says_about_places(bundled, said):
    said = ForDomain("geo", [said])
    for text in ("WHO", "Asian Development Bnk", UNKNOWN):
        built = bundled.resolve(text, domain="org")
        assert same_decision(ask(bundled, text, said, domain="org"), built)


class Unreachable(Capability):
    name = "service"

    def match(self, question):
        return Fail("no service")


class Unsearchable(Capability):
    name = "service"

    def search(self, question):
        raise ConnectionError("no service")


@pytest.mark.parametrize(
    "failing", [[Unreachable()], [Unsearchable()], [Unreachable(), inexact()]]
)
def test_a_failure_in_geo_counts_unless_org_has_the_answer(bundled, failing):
    texts = ["Asian Development Bnk", UNKNOWN]
    selection = [*bundled.capabilities, ForDomain("geo", failing)]
    with bundled.variant(capabilities=selection) as resolver:
        one_by_one = [resolver.resolve(text, domain="org") for text in texts]
        rows = resolver.bulk(texts, domain="org", on_error="keep").source
        for found, missing in (one_by_one, rows):
            assert found.entity_id == "org/oecd:provider:915"
            assert missing.status is ERROR
            assert missing.reasons == (ReasonCode.CAPABILITY_FAILED,)
            for result in (found, missing):
                [line] = result.explain().capability_answers
                assert "service: failed" in line
        # Agencies of several countries are called "Bulgaria".
        parsed = resolver.parse("Gifts from Bulgaria to WHO", domain="org")
    assert [one.entity_id for one in parsed.entities] == ["org/oecd:provider:928"]
    [dropped] = parsed.dropped_spans
    assert (dropped.surface, dropped.reason) == ("Bulgaria", "capability_failed")


def test_a_failure_that_is_set_aside_is_asked_again(bundled):
    answers = iter([Fail("no service"), Match(id="groups/UN")])

    class Recovers(Capability):
        def match(self, question):
            return next(answers)

    selection = [*bundled.capabilities, ForDomain("geo", [Recovers()])]
    with bundled.variant(capabilities=selection) as resolver:
        found = [
            resolver.resolve_id("Asian Development Bnk", domain="org") for _ in range(2)
        ]
    assert found == ["org/oecd:provider:915", "groups/UN"]


def test_a_reranker_that_withdraws_the_answer_leaves_the_failure(bundled):
    asked = []

    class Judge(Capability):
        def rerank(self, question):
            asked.append(question.text)
            return Reject("not a bank")

    # Agencies of several countries are called "Bulgaria".
    texts = ["Asian Development Bnk", "Bulgaria"]
    selection = [*bundled.capabilities, ForDomain("geo", [Unreachable()]), Judge()]
    with bundled.variant(capabilities=selection) as resolver:
        for text in texts:
            assert resolver.resolve(text, domain="org").status is ERROR
        rows = resolver.bulk(texts, domain="org", on_error="keep").source
        assert [row.status for row in rows] == [ERROR, ERROR]
    # The row that failed already is not asked about.
    assert asked == [texts[0]] * 2


def test_a_failure_counts_if_no_other_domain_is_loaded():
    context = {"entity_types": ["org"]}
    with Resolver.auto(
        domains=["geo"], warm=False, capabilities=[DefaultMatching(), Unreachable()]
    ) as places:
        for text in ("NATO", UNKNOWN):
            assert places.resolve(text, context=context).status is ERROR


def test_org_counts_what_geo_says_about_a_body(bundled):
    said = ForDomain("geo", [exact(Match(id="groups/UN"))])
    with bundled.variant(capabilities=[*bundled.capabilities, said]) as resolver:
        assert resolver.resolve_id(UNKNOWN, domain="org") == "groups/UN"
        # The filter of the caller excludes the body. The domain does not.
        result = resolver.resolve(UNKNOWN, domain="org", context={"country": "KEN"})
        assert result.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)
        rules = result.explain().applied_rules
    assert rules
    assert not [rule for rule in rules if "domain" in rule]
    # A capability for every domain is told that the call leaves its answer out.
    everywhere = exact(Match(id="country/FRA"))
    selection = [*bundled.capabilities, everywhere]
    with bundled.variant(capabilities=selection) as resolver:
        result = resolver.resolve(UNKNOWN, domain="org")
        [rule] = result.explain().applied_rules
    assert "domain" in rule


def test_org_stores_no_place_against_an_answer(bundled):
    said = exact(Match(id="org/oecd:provider:928"))
    result = ask(bundled, "France", said, domain="org")
    assert result.entity_id == "org/oecd:provider:928"
    assert ask(bundled, "France", said).status is AMBIGUOUS


def test_a_capability_can_use_the_context_in_a_call_of_its_own(bundled):
    def look_up(questions):
        found = [
            bundled.resolve_id(q.text, domain="geo", context=q.context)
            for q in questions
        ]
        assert found == ["country/FRA"]
        return [Match(id="org/oecd:provider:928")]

    said = Exact("own", look_up)
    assert ask(bundled, "France", said, domain="org").is_resolved


# Policies and review


def test_min_tier_asks_for_no_suggestion(world):
    calls, certain = [], []
    match = near(0.89, id=world.other)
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
    capability = exact(Match(id=world.other))
    result = ask(world.base, text, capability, prefer_types=kind)
    assert result.reasons == (ReasonCode.CAPABILITY_CONFLICT,)
    result = ask(world.base, text, capability, PreferTypes(kind))
    assert result.status is AMBIGUOUS


def test_a_suggestion_is_reviewed_and_an_exact_answer_is_not(world, tmp_path):
    owner = world.stored[1]
    certain = ask(world.base, "one", exact(Match(id=owner)))
    suggested = ask(world.base, UNKNOWN, inexact(near(1, id=owner)))
    rows = BulkResult(
        values=[certain, suggested], source=[certain, suggested], kind="list"
    )
    for min_tier in ("exact", None):
        path = tmp_path / "review.csv"
        rows.to_review(path, min_tier=min_tier)
        review = path.read_text()
        assert UNKNOWN in review
        assert "one," not in review


# Failure, time, cache and explanation


@pytest.mark.parametrize(
    "reply",
    [
        lambda asked: _broken(),
        lambda asked: None,
        lambda asked: [None for _ in asked],
        lambda asked: "A",
        lambda asked: {**dict.fromkeys(asked), Question("another"): None},
        lambda asked: dict.fromkeys(asked, Reject),
        lambda asked: dict.fromkeys(asked, (Reject(),)),
        lambda asked: dict.fromkeys(asked, (Match(id="co/A17"),)),
        lambda asked: dict.fromkeys(
            asked, Candidate(id="co/A17", score=1, accept=True)
        ),
        lambda asked: dict.fromkeys(asked, "co/A17"),
        lambda asked: dict.fromkeys(asked, Fail("the service is down")),
        lambda asked: (_ for _ in ()).throw(TimeoutError("client")),
    ],
)
def test_failed_call_is_an_error_and_is_not_cached(world, reply, caplog):
    calls = []

    class Flaky(Capability):
        name = "register"

        def match_bulk(self, questions):
            calls.append(questions)
            if len(calls) == 1:
                return reply(questions)
            return dict.fromkeys(questions, Match(id=world.other))

    capability = Flaky()
    capabilities = [*world.base.capabilities, capability]
    with (
        world.base.variant(capabilities=capabilities) as resolver,
        caplog.at_level(logging.WARNING),
    ):
        result = resolver.resolve(world.stored[0])
        assert (result.status, result.entity_id) == (ERROR, None)
        assert result.reasons == (ReasonCode.CAPABILITY_FAILED,)
        assert len(calls) == 1
        assert ReasonCode.CAPABILITY_FAILED.value in result.explain().as_text()
        assert len(calls) == 1
        assert resolver.resolve(world.stored[0]).status is AMBIGUOUS
        assert len(calls) == 2


@pytest.mark.parametrize(
    "reply",
    [
        lambda question: [question.text],
        lambda question: {question.text: None},
        lambda question: {Question(question.text): None, question: None},
        lambda question: {question: question.text},
        lambda question: {question: [Match(name=question.text)]},
    ],
)
def test_the_log_of_an_invalid_reply_leaves_out_the_texts(world, reply, caplog):
    secret = "Account 991 of Jane Doe"

    class Careless(Capability):
        name = "register"

        def match_bulk(self, questions):
            return reply(questions[0])

    result = ask(world.base, secret, Careless())
    assert result.reasons == (ReasonCode.CAPABILITY_FAILED,)
    assert "register" in caplog.text
    assert "991" not in caplog.text


class _Listed(Capability):
    name = "register"

    def match_bulk(self, questions):
        return [None for _ in questions]


class _Lowered(Capability):
    name = "register"

    def match(self, question):
        return question.lower()


@pytest.mark.parametrize(
    ("capability", "cause"), [(_Listed(), "got list"), (_Lowered(), "question.text")]
)
def test_the_log_says_why_a_method_that_misreads_the_interface_fails(
    world, capability, cause, caplog
):
    # The message is all that tells the author what to change.
    result = ask(world.base, UNKNOWN, capability)
    assert result.reasons == (ReasonCode.CAPABILITY_FAILED,)
    assert cause in caplog.text


class _NoQuestion(Capability):
    name = "register"

    def match(self):
        return None


class _TwoArguments(Capability):
    name = "register"

    def match_bulk(self, questions, limit):
        return {}


@pytest.mark.parametrize(
    ("capability", "method"),
    [
        (_Listed(), "match_bulk()"),
        (_NoQuestion(), "match()"),
        (_TwoArguments(), "match_bulk()"),
    ],
)
def test_a_method_with_the_wrong_form_is_named(world, capability, method):
    with world.base.variant(
        capabilities=[*world.base.capabilities, capability]
    ) as resolver:
        assert method in resolver.resolve(UNKNOWN).explain().as_text()
        with pytest.raises(ResolutionError) as raised:
            resolver.resolve_id(UNKNOWN)
    assert "register" in str(raised.value)
    assert method in (raised.value.hint or "")


def test_one_text_can_fail_with_a_reason(world):
    """The reason is where the user looks, and the other texts keep their answers."""

    class Service(Capability):
        def match(self, question):
            if question.text == "refused":
                return Fail("the model refused it")
            if question.text == "broken":
                raise KeyError("Account 991")
            return Match(id=world.other)

    with world.base.variant(
        capabilities=[*world.base.capabilities, Service()]
    ) as resolver:
        rows = resolver.bulk(values=["refused", "broken", UNKNOWN], on_error="null")
        refused, broken, answered = rows.source
        assert answered.entity_id == world.other
        assert refused.reasons == broken.reasons == (ReasonCode.CAPABILITY_FAILED,)
        assert "the model refused it" in refused.explain().as_text()
        assert "KeyError" in broken.explain().as_text()
        assert "991" not in broken.explain().as_text()
        with pytest.raises(ResolutionError) as raised:
            resolver.resolve_id("refused")
        assert "the model refused it" in (raised.value.hint or "")
        assert "log" not in (raised.value.hint or "")
        assert raised.value.__cause__ is None
        with pytest.raises(ResolutionError, match="Service") as raised:
            resolver.resolve_id("broken")
        assert "log" in (raised.value.hint or "")
        assert isinstance(raised.value.__cause__, KeyError)


def test_errors_and_explanations_name_what_a_capability_said(world):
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
            (lambda: resolver.bulk(values=[UNKNOWN], on_no_match="raise"), NO_MATCH),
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
        Exact("register", _broken),
    ]
    with world.base.variant(capabilities=selection) as resolver:
        with pytest.raises(ResolutionError) as raised:
            resolver.require_id(UNKNOWN)
        assert "register" in (raised.value.hint or "")
        assert "register" in resolver.resolve(UNKNOWN).explain().as_text()

    # The capability's name for the entity is not the text of the query.
    name, owner = world.stored
    selection = [*world.base.capabilities, exact(Match(name=name))]
    with world.base.variant(capabilities=selection) as resolver:
        for text in (UNKNOWN, name):
            card = resolver.resolve(text).explain()
            assert card.entity_id == owner
            named = any(name.lower() in line for line in card.winner.evidence_text)
            assert named is (text == name)

    # An ambiguity that no capability caused keeps its own advice.
    weak = inexact(near(0.5, id=world.other))
    with world.base.variant(capabilities=[*world.base.capabilities, weak]) as resolver:
        with pytest.raises(AmbiguousResolutionError) as raised:
            resolver.require_id(world.unclear)
        assert "model" not in (raised.value.hint or "")


@pytest.mark.parametrize("answer", ["co/A17", [Match(id="co/A17")], [None], Reject()])
def test_search_returns_candidates(world, answer):
    capability = Inexact("model", fixed(answer))
    result = ask(world.base, UNKNOWN, capability)
    assert result.reasons == (ReasonCode.CAPABILITY_FAILED,)
    capabilities = [*world.base.capabilities, capability]
    with world.base.variant(capabilities=capabilities) as resolver:
        for lookup in (resolver.entity, resolver.resolve_id):
            with pytest.raises(ResolutionError) as raised:
                lookup(UNKNOWN)
            assert raised.value.status is ERROR


def test_best_chooses_nothing_that_capabilities_disagree_about(world):
    other, third = Match(id=world.other), Match(id=world.third)
    close = [
        inexact(near(0.8, id=entity_id), name=name)
        for name, entity_id in (("one", world.other), ("two", world.third))
    ]
    for pair in (
        [rejects(), exact(other)],
        [exact(other, name="one"), exact(third, name="two")],
        close,
    ):
        for capabilities in (pair, pair[::-1]):
            selection = [*world.base.capabilities, *capabilities]
            with world.base.variant(capabilities=selection) as resolver:
                assert resolver.resolve(UNKNOWN).is_ambiguous
                assert resolver.resolve_id(UNKNOWN, on_ambiguous="best") is None
    # One names a code that two records share, and the other one of the two.
    rows = [{"id": n, "name": n, "reg": "77"} for n in ("A", "B")]
    both = exact(Match(code=("reg", "77")), name="one")
    with Resolver.from_records(
        rows, name="name", id="id", codes=["reg"], cache=False
    ) as own:
        pair = [both, exact(Match(id="custom/B"), name="two")]
        for capabilities in (pair, pair[::-1]):
            selection = [*own.capabilities, *capabilities]
            with own.variant(capabilities=selection) as resolver:
                assert resolver.resolve_id(UNKNOWN, on_ambiguous="best") is None
    # A single capability disagrees with nobody, and a stored name comes first.
    text, owner = world.stored
    lost = Match(id="nowhere/1")
    unsure = inexact(near(0.9, id=world.other), near(0.8, id="nowhere/1"))
    for asked, capability, best in (
        (text, exact(other), owner),
        (text, exact(lost), owner),
        (UNKNOWN, unsure, world.other),
    ):
        selection = [*world.base.capabilities, capability]
        with world.base.variant(capabilities=selection) as resolver:
            assert resolver.resolve(asked).is_ambiguous
            assert resolver.resolve_id(asked, on_ambiguous="best") == best


def test_candidate_accepts_only_true_or_false():
    assert Candidate(id="a", score=0.5, accept=np.float64(0.9) > 0.8).accept is True
    for value in ("false", "", None, pd.NA):
        with pytest.raises(ValueError):
            Candidate(id="a", score=0.5, accept=value)


def test_capability_time_counts_towards_the_timeout(world):
    def slow(questions):
        time.sleep(0.3)
        return [Match(id=world.other) for _ in questions]

    capability = Exact("slow", slow)
    capabilities = [*world.base.capabilities, capability]
    with world.base.variant(capabilities=capabilities) as resolver:
        result = resolver.resolve(UNKNOWN, timeout=0.2)
        assert (result.status, result.reasons) == (ERROR, (ReasonCode.TIMEOUT,))
        assert "'slow'" in result.explain().applied_rules[0]
        with pytest.raises(ResolutionTimeoutError) as raised:
            resolver.resolve_id(UNKNOWN, timeout=0.2)
        assert "'slow'" in (raised.value.hint or "")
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
            yield Candidate(**{kind: value}, score=0.9, accept=True)

    capability = Inexact("model", lambda asked: [[*matches(q.text)] for q in asked])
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
        capabilities=[DefaultMatching(), capability],
    ) as resolver:
        assert len(ids(resolver.resolve("zzqx"))) > 1
        store = resolver._runner.store_for_domain("custom")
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
    capability = exact(Match(id=world.other), calls=calls)
    capabilities = [*world.base.capabilities, capability]
    with world.base.variant(capabilities=capabilities) as resolver:
        # snap() resolves the same text without the capability.
        assert resolver.snap(query=world.typo, candidates=[text]) == text
        assert resolver.resolve(text).status is AMBIGUOUS
        assert resolver.snap(query=world.typo, candidates=[text]) == text
        assert resolver.resolve(text).status is AMBIGUOUS
        assert len(calls) == 1
        assert world.base.resolve_id(text) == owner


def test_explain_names_the_capability_without_asking_again(world):
    calls = []
    capability = inexact(near(0.97, id=world.other), name="org-model", calls=calls)
    capabilities = [*world.base.capabilities, capability]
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


def test_every_lookup_method_uses_capabilities(world):
    capability = exact(Match(id=world.other))
    capabilities = [*world.base.capabilities, capability]
    with (
        world.base.variant(capabilities=capabilities) as resolver,
        rk.override(resolver),
    ):
        name = resolver.entity(world.other).canonical_name
        assert resolver.resolve_id(UNKNOWN) == world.other
        assert resolver.require_id(UNKNOWN) == world.other
        assert resolver.resolve(UNKNOWN, to="name") == name
        assert resolver.resolve(UNKNOWN).explain().entity_id == world.other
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
    for capability in (
        exact(),
        exact(Match(id=world.other)),
        exact(Match(id="nowhere/1")),
        rejects(),
        inexact(near(0.9, id=world.other)),
        inexact(near(0.5, id=world.other)),
        exact(near(1, id=world.other)),
    ):
        capabilities = [*world.base.capabilities, capability]
        with world.base.variant(capabilities=capabilities) as resolver:
            rows = resolver.bulk(values=texts, context=context, on_error="null").source
            for text, row in zip(texts, rows, strict=True):
                assert same_decision(row, resolver.resolve(text, context=context))
                if row.is_resolved:
                    assert row.explain().entity_id == row.entity_id


def test_a_fingerprint_refuses_a_capability(world):
    capabilities = [*world.base.capabilities, exact()]
    with world.base.variant(capabilities=capabilities) as resolver:
        for call in (resolver.fingerprint, resolver.snapshot):
            with pytest.raises(FingerprintError):
                call()


def test_profile_shows_capabilities_and_the_threshold():
    register = exact(version="2", overrides_stored=True)
    selection = [DefaultMatching(), register, inexact()]
    with Resolver.from_records(
        ROWS, id="key", name="name", cache=False, warm=False, capabilities=selection
    ) as resolver:
        profile = resolver.profile
        domain = profile.for_domain("custom")
        assert domain.threshold == 0.7
        assert [
            (one.name, one.version, one.methods, one.overrides_stored)
            for one in domain.custom
        ] == [("register", "2", ("match",), True), ("model", None, ("search",), False)]
        assert domain.custom[0].settings["batch_size"] == 256
        with pytest.raises(TypeError):
            domain.custom[0].settings["batch_size"] = 1
        assert profile.custom_capabilities.enabled
        with resolver.variant(capabilities=[DefaultMatching()]) as plain:
            assert not plain.profile.custom_capabilities.enabled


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
    ],
)
def test_invalid_reference(fields):
    with pytest.raises(ValueError):
        Match(**fields)
    with pytest.raises(ValueError):
        Candidate(**fields, score=0.5)


@pytest.mark.parametrize("score", [1.1, -0.1, float("nan"), True, None])
def test_invalid_score(score):
    with pytest.raises(ValueError):
        Candidate(id="a/b", score=score)


class _Match(Capability):
    def match(self, question):
        return None


def _open(*capabilities, **options) -> Resolver:
    return Resolver.from_records(
        ROWS,
        id="key",
        name="name",
        cache=False,
        warm=False,
        capabilities=capabilities,
        **options,
    )


@pytest.mark.parametrize(
    ("attribute", "value"),
    [
        ("name", " "),
        ("name", None),
        ("version", ""),
        ("version", 2),
        ("batch_size", 0),
        ("batch_size", True),
        ("hint_keys", {"sector": 1}),
        ("hint_keys", "sector"),
        ("hint_keys", frozenset({" "})),
        ("overrides_stored", "yes"),
    ],
)
def test_invalid_attribute(attribute, value):
    kind = type("Odd", (_Match,), {attribute: value})
    with pytest.raises((TypeError, ValueError), match=attribute.split("_")[0]):
        _open(kind())


class _AsyncMatch(Capability):
    async def match(self, question):
        await asyncio.sleep(0)


class _AsyncBulk(Capability):
    async def search_bulk(self, questions):
        yield {}


class _Misspelt(Capability):
    def macth(self, question):
        return None


@pytest.mark.parametrize("kind", [_AsyncMatch, _AsyncBulk, _Misspelt, Capability])
def test_a_class_that_cannot_answer_is_refused_on_opening(kind):
    with pytest.raises(TypeError):
        _open(kind())


@pytest.mark.parametrize("method", ["match", "search", "rerank"])
def test_a_class_has_one_form_of_a_method(method):
    single = {method: lambda self, question: None}
    bulk = {f"{method}_bulk": lambda self, questions: {}}
    both = type("Both", (Capability,), single | bulk)
    for kind in (both, type("Inherits", (both,), {})):
        with pytest.raises(TypeError, match=rf"{method}_bulk\(\)"):
            _open(kind())
    # Two classes can have one form each, in any order.
    one, many = (type("Part", (Capability,), form) for form in (single, bulk))
    for bases in ((one,), (many, one), (one, many)):
        _open(type("Faster", bases, bulk if bases == (one,) else {})()).close()
    default = {f"{method}_bulk": getattr(Capability, f"{method}_bulk")}
    _open(type("Reset", (many,), single | default)()).close()


def test_a_bulk_method_can_ask_the_single_form_of_a_subclass():
    class Threaded(Capability):
        def match_bulk(self, questions):
            with ThreadPoolExecutor(2) as pool:
                return dict(
                    zip(questions, pool.map(self.match, questions), strict=True)
                )

    class Known(Threaded):
        def match(self, question):
            return Match(id="custom/A17") if question.text == "the first" else None

    with _open(Known()) as resolver:
        assert resolver.resolve_id("the first") == "custom/A17"


@pytest.mark.parametrize(
    "selection",
    [
        [_Match(), same := exact(), same],
        [same, ForDomain("custom", [same])],
    ],
)
def test_one_object_cannot_be_declared_twice(selection):
    with pytest.raises(ValueError, match="Duplicate"):
        _open(*selection)


def test_objects_with_one_name_are_told_apart():
    selection = exact(Match(id="custom/A17")), exact(Match(id="custom/B28"))
    with _open(*selection) as resolver:
        custom = resolver.profile.for_domain("custom").custom
        assert [one.name for one in custom] == ["register", "register#2"]
        card = resolver.resolve(UNKNOWN).explain()
        assert card.status is AMBIGUOUS
        assert "register#2" in card.as_text()
    # A numbered name can already be the name of another object, which still answers.
    taken = exact(Match(id="custom/B28"), "register#2")
    silent = [exact(), exact()]
    for selection in ([*silent, taken], [taken, *silent]):
        with _open(*selection) as resolver:
            custom = resolver.profile.for_domain("custom").custom
            assert {one.name for one in custom} == {
                "register",
                "register#2",
                "register#3",
            }
            assert resolver.resolve_id(UNKNOWN) == "custom/B28"


# The documented examples

GUIDE = Path(__file__).parents[2] / "docs/how-to/write-your-own-capability.md"


def _embed(texts: list[str]) -> np.ndarray:
    """A stand-in for a model that knows what one description means."""

    def vector(name: str) -> np.ndarray:
        name = "World Bank" if name == "the lender on H Street" else name
        found = np.random.default_rng(crc32(name.encode())).normal(size=64)
        return found / np.linalg.norm(found)

    return np.array([vector(text) for text in texts])


class _Response:
    def __init__(self, rows: list[dict[str, str | None]]) -> None:
        self._rows = rows

    def raise_for_status(self) -> None:
        pass

    def json(self) -> list[dict[str, str | None]]:
        return self._rows


class _Client:
    """A stand-in for an HTTP client whose service knows one company."""

    def __init__(self, *, base_url: str, headers: dict[str, str], timeout: float):
        assert headers == {"Authorization": "Bearer secret"}

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def post(self, url: str, json: dict[str, list[str]]) -> _Response:
        assert url == "/lookup"
        known = {"Safaricom": "KEN"}
        return _Response([{"iso3": known.get(name)} for name in json["names"]])


def test_the_guide_prints_what_it_says(monkeypatch, capsys, tmp_path):
    """Run the Python blocks of the guide in order, as a reader would."""
    monkeypatch.setenv("REGISTER_TOKEN", "secret")
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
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
        said += re.findall(r"^ *print\(.*?\)(?:  # (.*))?$", source, re.M)
    printed = capsys.readouterr().out.splitlines()
    # A call without a comment prints something that the guide does not quote.
    assert [p if s else "" for p, s in zip(printed, said, strict=True)] == said

    # The guide defines this class and does not use it.
    register = namespace["Register"]
    assert isinstance(register, type)
    with Resolver.auto(
        domains=["geo"], warm=False, capabilities=[register("https://register.test")]
    ) as resolver:
        rows = resolver.bulk(values=["Safaricom", "zzqx"], to=None)
        assert [row.entity_id for row in rows] == ["country/KEN", None]
