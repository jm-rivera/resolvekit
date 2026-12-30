"""Capabilities whose answers win over stored names."""

from dataclasses import dataclass, field

import pandas as pd
import pytest

from resolvekit import Resolver, SentinelBlocklist
from resolvekit._core.model import ReasonCode, ResolutionStatus
from resolvekit.capabilities import (
    Candidate,
    Capability,
    DefaultMatching,
    ForDomain,
    Match,
    Reject,
)

RESOLVED = ResolutionStatus.RESOLVED
AMBIGUOUS = ResolutionStatus.AMBIGUOUS
NO_MATCH = ResolutionStatus.NO_MATCH

KENYA, FRANCE = "country/KEN", "country/FRA"
UNICEF = "org/oecd:provider:963"


@dataclass(frozen=True, eq=False)
class Reviewed(Capability):
    """Answers that a person has checked, for each text or for a text in a country."""

    overrides_stored = True

    answers: dict
    asked: list[str] = field(default_factory=list)

    def match(self, question):
        self.asked.append(question.text)
        country = question.context.country
        return self.answers.get((question.text, country)) or self.answers.get(
            question.text
        )


@dataclass(frozen=True, eq=False)
class Ordinary(Reviewed):
    overrides_stored = False


@dataclass(frozen=True, eq=False)
class Searches(Capability):
    asked: list[str] = field(default_factory=list)

    def search(self, question):
        self.asked.append(question.text)
        return [Candidate(id=UNICEF, score=0.9, accept=True)]


@pytest.fixture(scope="module", params=["one domain", "several"])
def base(request):
    domains = ["geo"] if request.param == "one domain" else ["geo", "org"]
    with Resolver.auto(domains=domains, warm=False) as resolver:
        yield resolver


class Outcomes:
    """The decision about one text from each method that asks capabilities."""

    def __init__(self, base, *capabilities):
        self.resolver = base.variant(capabilities=[DefaultMatching(), *capabilities])

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.resolver.close()

    def __call__(self, text, **options):
        result = self.resolver.resolve(text, **options)
        [row] = self.resolver.bulk(values=[text], to=None, **options)
        assert (row.status, row.entity_id) == (result.status, result.entity_id)
        assert row.reasons == result.reasons
        parsed = self.resolver.parse(f"Sent to {text}", **options)
        found = [one for one in parsed.entities if one.surface == text]
        if result.status is NO_MATCH:
            assert found == []
        else:
            [mention] = found
            assert mention.status is result.status
            assert mention.entity_id == result.entity_id
        assert result.explain().status is result.status
        return result.status, result.entity_id, result.reasons[0]


def test_an_overriding_match_wins_over_the_stored_name(base):
    search = Searches()
    with Outcomes(base, Reviewed({"France": Match(id=KENYA)}), search) as outcome:
        assert outcome("France") == (RESOLVED, KENYA, ReasonCode.CAPABILITY_MATCH)
    # The answer leaves nothing to search for.
    assert search.asked == []
    with Outcomes(base, Ordinary({"France": Match(id=KENYA)})) as outcome:
        assert outcome("France")[0] is AMBIGUOUS


def test_an_overriding_answer_wins_over_ordinary_capabilities(base):
    ordinary = Ordinary({"France": Match(id=FRANCE), "Italy": Reject()})
    for order in (list, lambda pair: pair[::-1]):
        reviewed = Reviewed(
            {
                "France": Match(id=KENYA),
                "Italy": Match(id="country/ITA"),
                "Spain": Reject("a restaurant"),
            }
        )
        with Outcomes(base, *order([ordinary, reviewed])) as outcome:
            assert outcome("France")[:2] == (RESOLVED, KENYA)
            assert outcome("Italy")[:2] == (RESOLVED, "country/ITA")
            assert outcome("Spain") == (NO_MATCH, None, ReasonCode.CAPABILITY_REJECTED)
            assert (
                "a restaurant" in outcome.resolver.resolve("Spain").explain().as_text()
            )


@pytest.mark.parametrize(
    ("answers", "status", "entity_id"),
    [
        ([Match(id=KENYA), Match(id=KENYA)], RESOLVED, KENYA),
        ([Match(id=KENYA), Match(code=("iso3", "KEN"))], RESOLVED, KENYA),
        ([Match(id=KENYA), Match(id="country/ITA")], AMBIGUOUS, None),
        ([Match(id=KENYA), Reject()], AMBIGUOUS, None),
        ([Reject(), Reject()], NO_MATCH, None),
        ([Reject(), None], NO_MATCH, None),
        ([None, None], RESOLVED, FRANCE),
    ],
)
def test_overriding_answers_among_themselves(base, answers, status, entity_id):
    reviewed = [Reviewed({"France": answer} if answer else {}) for answer in answers]
    ordinary = Ordinary({"France": Match(id=FRANCE)})
    with Outcomes(base, *reviewed, ordinary) as outcome:
        assert outcome("France")[:2] == (status, entity_id)
        if status is AMBIGUOUS:
            named = {c.entity_id for c in outcome.resolver.resolve("France").candidates}
            assert named == {a.id for a in answers if isinstance(a, Match)}


def test_the_filters_and_the_unknown_record_rule_apply(base):
    reviewed = Reviewed({"France": Match(id=KENYA), "Italy": Match(id="nowhere/1")})
    with Outcomes(base, reviewed) as outcome:
        assert outcome("Italy") == (
            NO_MATCH,
            None,
            ReasonCode.CAPABILITY_UNKNOWN_ENTITY,
        )
        within = {"parent_ids": ["Europe"]}
        assert outcome("France", context=within) == (
            NO_MATCH,
            None,
            ReasonCode.FILTERED_BY_CONSTRAINT,
        )
        for lookup in ({}, {"from_system": "iso3"}):
            result = outcome.resolver.resolve("France", context=within, **lookup)
            [rule] = result.explain().applied_rules
            assert "geo_containment_constraint" in rule
        within = {"parent_ids": ["Africa"]}
        assert outcome("France", context=within)[:2] == (RESOLVED, KENYA)


def test_a_scoped_rejection_closes_only_its_domain():
    """Unlike a match, a rejection says nothing about the other domains."""
    name = "Palestinian Authority"
    with Resolver.auto(domains=["geo", "org"], warm=False) as base:
        for domain, left in (
            ("geo", "org/oecd:provider:551"),
            ("org", "country/PSE"),
        ):
            scoped = ForDomain(domain, [Reviewed({name: Reject()})])
            with base.variant(capabilities=[DefaultMatching(), scoped]) as resolver:
                assert resolver.resolve_id(name) == left
                [row] = resolver.bulk(values=[name], to=None)
                assert row.entity_id == left


def test_equal_texts_with_different_contexts_get_their_own_answers(base):
    """The answer of one row reaches no other row, whichever comes first."""
    reviewed = Reviewed(
        {
            ("Georgia", "KE"): Match(id=KENYA),
            ("Georgia", "FR"): Reject("a street"),
        }
    )
    countries = ["KE", "FR", None, "KE", None]
    expected = [KENYA, None, "country/GEO", KENYA, "country/GEO"]
    with Outcomes(base, reviewed) as outcome:
        resolver = outcome.resolver
        context = {"country": pd.Series(countries)}
        for order in (1, -1):
            rows = resolver.bulk(
                values=["Georgia"] * 5,
                to=None,
                context={"country": context["country"][::order].reset_index(drop=True)},
                domain="geo",
            )
            assert [row.entity_id for row in rows] == expected[::order]
        # Each question is sent once in a call.
        assert len(reviewed.asked) == 6
        for country, entity_id in zip(countries, expected, strict=True):
            context = {"country": country}
            result = resolver.resolve("Georgia", context=context, domain="geo")
            assert result.entity_id == entity_id
            parsed = resolver.parse("In Georgia", context=context, domain="geo")
            assert [one.entity_id for one in parsed.entities] == (
                [entity_id] if entity_id else []
            )


def test_an_overriding_answer_settles_a_corrected_mention(base):
    """A correction is dropped unless it leads to what was detected."""
    answers = {"Frnace": Match(id=KENYA)}
    for kind, wins in ((Reviewed, True), (Ordinary, False)):
        with base.variant(capabilities=[DefaultMatching(), kind(answers)]) as resolver:
            parsed = resolver.parse(
                "Sent to Frnace", correct_spelling=True, domain="geo"
            )
            assert ([one.entity_id for one in parsed.entities] == [KENYA]) is wins


def test_group_columns_follow_overriding_answers(base):
    reviewed = Reviewed({"France": Match(id=KENYA), "Kenya": Reject()})
    with base.variant(capabilities=[DefaultMatching(), reviewed]) as resolver:
        africa = resolver.group("Africa", source="OECD")
        with pytest.warns(UserWarning):
            assert africa.contains(["France", "Kenya", "Ghana"]) == [True, False, True]


def test_an_overriding_answer_wins_over_the_blocklist(base):
    reviewed = Reviewed({"unknown": Match(id=KENYA), "n/a": Reject("left empty")})
    ordinary = Ordinary({"unknown": Match(id=FRANCE), "tbd": Match(id=FRANCE)})
    search = Searches()
    selection = [DefaultMatching(), reviewed, ordinary, search]
    with base.variant(capabilities=selection) as resolver:
        texts = ["unknown", "n/a", "tbd"]
        rows = [
            (KENYA, ReasonCode.CAPABILITY_MATCH),
            (None, ReasonCode.CAPABILITY_REJECTED),
            (None, ReasonCode.SENTINEL_BLOCKED),
        ]
        bulk = resolver.bulk(values=texts)
        for text, row, (entity_id, reason) in zip(texts, bulk, rows, strict=True):
            for result in (row, resolver.resolve(text)):
                assert (result.entity_id, result.reasons) == (entity_id, (reason,))
                assert result.explain().reasons == [reason.value]
        unanswered = [one.resolve("tbd").explain() for one in (resolver, base)]
        assert unanswered[0] == unanswered[1]
        assert not ordinary.asked
        assert not search.asked


@pytest.mark.parametrize("domains", [["geo"], ["geo", "org"]])
def test_an_overriding_answer_wins_over_the_blocklist_in_parse(domains):
    text = "Kenya, France, Ghana, Uganda, unknown, other"
    blocklist = SentinelBlocklist(extra={"Kenya", "France", "Ghana"})
    answers = {
        "Kenya": Match(id=FRANCE),
        "France": Reject(),
        "unknown": Match(id=KENYA),
    }
    reviewed = Reviewed(answers)
    # Only the organization data has names such as "Other".
    several = len(domains) > 1
    ordinary = Ordinary({"Ghana": Match(id=FRANCE)})
    search = Searches()
    selection = [DefaultMatching(), reviewed, ordinary, search]
    with Resolver.auto(
        domains=domains,
        capabilities=selection,
        sentinel_blocklist=blocklist,
        warm=False,
    ) as resolver:
        for include_nil in (False, True):
            parsed = resolver.parse(text, include_nil=include_nil)
            linked = {one.surface: one.entity_id for one in parsed.entities}
            expected = {"Kenya": FRANCE, "Uganda": "country/UGA"}
            assert linked == expected | ({"unknown": KENYA} if several else {})
            dropped = {(one.surface, one.reason) for one in parsed.dropped_spans}
            assert dropped == {
                ("France", "capability_rejected"),
                ("Ghana", "sentinel"),
                *([("other", "sentinel")] if several else []),
            }
        assert set(ordinary.asked) == {"Uganda"}
        assert not search.asked


def test_a_context_that_matches_nothing_warns_when_a_blocked_text_is_asked(base):
    reviewed = Reviewed({"unknown": Match(id=KENYA)})
    context = {"parent_ids": ["Nowhere at all"]}
    with base.variant(capabilities=[DefaultMatching(), reviewed]) as resolver:
        with pytest.warns(UserWarning, match="Nowhere at all"):
            resolver.resolve("unknown", context=context)
        with pytest.warns(UserWarning, match="Nowhere at all"):
            resolver.bulk(values=["unknown"], context=context)


def test_a_scoped_rejection_of_a_code_or_blocked_text_lists_no_guesses():
    rejected = ForDomain("geo", [Reviewed({"FRA": Reject(), "Kenya": Reject()})])
    blocklist = SentinelBlocklist(extra={"Kenya"})
    with Resolver.auto(
        domains=["geo", "org"],
        capabilities=[DefaultMatching(), rejected],
        sentinel_blocklist=blocklist,
        warm=False,
    ) as resolver:
        for text, system in (("FRA", "iso2"), ("FRA", "iso3"), ("Kenya", None)):
            result = resolver.resolve(text, from_system=system)
            assert result.status is NO_MATCH
            assert not result.candidates


def test_an_overriding_answer_wins_over_a_given_code_system(base):
    @dataclass(frozen=True, eq=False)
    class ReviewedCodes(Reviewed):
        def match(self, question):
            self.asked.append(question.from_system)
            return self.answers.get(question.text)

    answers = {"FRA": Match(id=KENYA), "GHA": Reject(), "EAC": Match(id=FRANCE)}
    reviewed = ReviewedCodes(answers)
    ordinary = Ordinary({"UGA": Match(id=FRANCE)})
    codes = ["FRA", "GHA", "UGA", "ZZZ"]
    expected = [KENYA, None, "country/UGA", None]
    with base.variant(capabilities=[DefaultMatching(), reviewed, ordinary]) as resolver:
        for row, code, entity_id in zip(
            resolver.bulk(values=codes, from_system="iso3"),
            codes,
            expected,
            strict=True,
        ):
            assert row.entity_id == entity_id
            result = resolver.resolve(code, from_system="iso3")
            assert (result.entity_id, result.reasons) == (entity_id, row.reasons)
        assert set(reviewed.asked) == {"iso3"}
        assert not ordinary.asked
        africa = resolver.group("Africa", source="OECD")
        with pytest.warns(UserWarning):
            held = africa.contains(["FRA", "GHA", "UGA"], from_system="iso3")
        assert held == [True, False, True]
        # The OECD uses this code for a line of its own.
        assert not africa.contains("EAC", from_system="oecd:dotstat")


def test_an_explanation_shows_the_reason_of_a_match(base):
    reviewed = Reviewed({"Congo": Match(id=KENYA, reason="checked by Ana")})
    with base.variant(capabilities=[DefaultMatching(), reviewed]) as resolver:
        [answer] = resolver.resolve("Congo").explain().capability_answers
        assert KENYA in answer
        assert "checked by Ana" in answer


def test_the_profile_shows_who_overrides(base):
    selection = [DefaultMatching(), Reviewed({}), Ordinary({})]
    with base.variant(capabilities=selection) as resolver:
        custom = resolver.profile.for_domain("geo").custom
        assert [one.overrides_stored for one in custom] == [True, False]
