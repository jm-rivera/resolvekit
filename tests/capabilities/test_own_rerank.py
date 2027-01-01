"""Rerankers in resolve(), bulk(), parse() and suggest()."""

import itertools
import logging
import math
import pickle
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import pytest

from resolvekit import Resolver
from resolvekit._core.errors import (
    AmbiguousResolutionError,
    ResolutionError,
    ResolvekitWarning,
)
from resolvekit._core.model import CandidateSummary, MatchTier, ReasonCode
from resolvekit.capabilities import (
    Candidate,
    Capability,
    ForDomain,
    Match,
    PreferTypes,
    Question,
    Reject,
)
from resolvekit.specs import Column
from tests.capabilities.helpers import Exact, Inexact, fixed

COD, COG = "country/COD", "country/COG"
NGA, NER = "country/NGA", "country/NER"
TEXT = "Trade between Congo, France and the Ministry of Health"
PREFIXES = ("con", "belguim", "ministry of f", "ger", "un")


@dataclass(frozen=True, eq=False)
class Rerank(Capability):
    """Answers rerank() with *function*, and records what it is asked."""

    function: Callable[[Question], object]
    name: str = "Rerank"
    candidate_limit: int = 100
    asked: list[Question] = field(default_factory=list)

    def rerank(self, question):
        self.asked.append(question)
        return self.function(question)


def first(*entity_ids):
    """Score the given entities above all others."""
    return lambda q: [c.entity_id in entity_ids for c in q.candidates]


def without(*entity_ids):
    return lambda q: [None if c.entity_id in entity_ids else 0 for c in q.candidates]


def choose(entity_id):
    def function(question):
        ids = {c.entity_id for c in question.candidates}
        return Match(id=entity_id) if entity_id in ids else None

    return function


@pytest.fixture(scope="module", params=["one", "two"])
def base(request):
    domains = {"one": ["geo"], "two": ["geo", "org"]}[request.param]
    with Resolver.auto(domains=domains, warm=False) as resolver:
        yield resolver


@pytest.fixture(scope="module")
def both():
    with Resolver.auto(domains=["geo", "org"], warm=False) as resolver:
        yield resolver


def ids(result):
    return [candidate.entity_id for candidate in result.candidates]


def suggested(resolver, prefix, **options):
    return [hit.entity_id for hit in resolver.suggest(prefix, **options)]


def reviewed(result):
    return result.model_dump(exclude={"entity"})


@pytest.mark.parametrize(
    "function", [lambda _: None, lambda q: [3] * len(q.candidates)], ids=["none", "3"]
)
def test_no_opinion_and_equal_scores_change_nothing(base, function):
    texts = ["Congo", "Nigera", "Zairre", "France", "Bank", "Ministry of Health"]
    with base.variant(capabilities=[Rerank(function)]) as resolver:
        for text in texts:
            assert reviewed(resolver.resolve(text)) == reviewed(base.resolve(text))
        for prefix in PREFIXES:
            assert resolver.suggest(prefix) == base.suggest(prefix)
        assert list(map(reviewed, resolver.bulk(values=texts))) == list(
            map(reviewed, base.bulk(values=texts))
        )
        for found, expected in zip(
            resolver.parse(TEXT, correct_spelling=True).entities,
            base.parse(TEXT, correct_spelling=True).entities,
            strict=True,
        ):
            assert (found.surface, found.entity_id, found.score) == (
                expected.surface,
                expected.entity_id,
                expected.score,
            )


def test_scores_order_the_candidates_and_do_not_decide(base):
    assert ids(base.resolve("Congo")) == [COD, COG]
    with base.variant(capabilities=[Rerank(first(COG, NER))]) as resolver:
        for result in (resolver.resolve("Congo"), resolver.bulk(values=["Congo"])[0]):
            assert result.is_ambiguous
            assert ids(result) == [COG, COD]
        [mention] = resolver.parse("Aid to Congo rose").entities
        assert mention.entity_id is None
        # "best" follows the scores between exact matches. A weak guess is no match.
        best = resolver.bulk(values=["Congo", "Nigera"], to="iso3", on_ambiguous="best")
        assert list(best) == ["COG", None]
        assert ids(resolver.resolve("Nigera"))[:2] == [NER, NGA]


def test_the_match_stays_first_whatever_its_score(both):
    text = "Conservativ Party"
    context = {"country": "US"}
    expected = both.resolve(text, context=context)
    assert expected.is_resolved
    with both.variant(
        capabilities=[Rerank(lambda q: range(len(q.candidates)))]
    ) as resolver:
        result = resolver.resolve(text, context=context)
    assert (result.entity_id, result.score) == (expected.entity_id, expected.score)
    assert ids(result)[0] == expected.entity_id


def test_a_choice_is_a_suggestion_in_every_method(base):
    with base.variant(capabilities=[Rerank(choose(COG))]) as resolver:
        [mention] = resolver.parse("Aid to Congo rose").entities
        for result in (
            resolver.resolve("Congo"),
            resolver.bulk(values=["Congo"])[0],
            mention.resolution,
        ):
            assert result.entity_id == COG
            assert result.match_tier is MatchTier.SUGGESTED
            assert result.score == pytest.approx(0.89)
            assert result.reasons == (ReasonCode.CAPABILITY_SUGGESTION,)
            assert ids(result) == [COG, COD]
            assert result.candidates[0].matched_name == "Congo"


def test_choosing_the_answer_leaves_the_result_as_it_is(base):
    with base.variant(capabilities=[Rerank(choose(COD))]) as resolver:
        assert reviewed(resolver.resolve("Zairre")) == reviewed(base.resolve("Zairre"))


@pytest.mark.parametrize(
    "function", [lambda _: Reject("not here"), without(COD)], ids=["reject", "out"]
)
def test_an_answer_can_be_withdrawn(base, function):
    assert base.resolve("Zairre").entity_id == COD
    with base.variant(capabilities=[Rerank(function)]) as resolver:
        [bulk] = resolver.bulk(values=["Zairre"])
        for result in (resolver.resolve("Zairre"), bulk):
            assert result.status.value == "no_match"
            assert result.reasons == (ReasonCode.CAPABILITY_REJECTED,)
        assert not resolver.parse("Aid to Zairre", correct_spelling=True).entities


def test_a_rejection_keeps_the_candidates_and_its_reason(base, tmp_path):
    with base.variant(capabilities=[Rerank(lambda _: Reject("a river"))]) as resolver:
        result = resolver.resolve("Congo")
        assert ids(result) == [COD, COG]
        resolver.bulk(values=["Congo"]).to_review(tmp_path / "review.csv")
    assert "a river" in (tmp_path / "review.csv").read_text()


def test_candidates_that_are_taken_out(base):
    with base.variant(capabilities=[Rerank(without(COG))]) as resolver:
        result = resolver.resolve("Congo")
        assert result.is_ambiguous
        assert ids(result) == [COD]
    with base.variant(capabilities=[Rerank(without(COG, COD))]) as resolver:
        result = resolver.resolve("Congo")
        assert result.status.value == "no_match"
        assert ids(result) == []


def test_a_reranker_of_one_domain_leaves_the_others(both):
    # "Congo" names two countries, and "Conservativ Party" an organization.
    reject = ForDomain("org", [Rerank(lambda _: Reject())])
    with both.variant(capabilities=[reject]) as resolver:
        assert ids(resolver.resolve("Congo")) == [COD, COG]
        assert resolver.resolve("Conservativ Party").status.value == "no_match"
        result = resolver.resolve("Zairre")
        assert result.entity_id == COD


def test_the_limit_counts_only_the_domains_of_the_reranker(both):
    # Most names with a word that starts with "social" are of organizations.
    looks = Rerank(lambda _: None, candidate_limit=10)
    with both.variant(capabilities=[ForDomain("geo", [looks])]) as resolver:
        resolver.suggest("social")
        assert len(looks.asked[-1].candidates) == 10


def test_each_reranker_sees_what_the_one_before_it_left(base):
    checks = Rerank(lambda q: Reject() if q.answer else None, name="second")
    chain = [Rerank(choose(COG), name="first"), checks]
    with base.variant(capabilities=chain) as resolver:
        assert resolver.resolve("Congo").status.value == "no_match"
        assert checks.asked[0].answer.entity_id == COG
    # The last one decides.
    chain = [Rerank(lambda _: Reject(), name="first"), Rerank(choose(COD), name="last")]
    with base.variant(capabilities=chain) as resolver:
        assert resolver.resolve("Congo").entity_id == COD
    looks = Rerank(lambda _: None, name="last")
    with base.variant(
        capabilities=[Rerank(first(COG), name="first"), looks]
    ) as resolver:
        resolver.resolve("Congo")
        assert [c.entity_id for c in looks.asked[0].candidates][:2] == [COG, COD]


def test_what_is_settled_is_not_asked(both):
    looks = Rerank(lambda _: None)
    named = Exact(
        "named", lambda qs: [Match(id=COD) if "X" in q.text else None for q in qs]
    )
    with both.variant(capabilities=[named, looks]) as resolver:
        resolver.resolve("France")
        resolver.resolve("FRA")
        resolver.resolve("X-1")
        resolver.resolve("qqzzxxyy")
        resolver.resolve("Nigera", min_tier="fts")
        resolver.bulk(values=["Nigera"], min_tier="fts")
        resolver.resolve("COD", from_system="iso3")
        resolver.snap(query="Nigera", candidates=[NGA, NER])
        assert looks.asked == []
        resolver.bulk(values=["Nigera", "France", "Nigera"])
        assert [q.text for q in looks.asked] == ["Nigera"]


KINDS = {7: "fund", 8: "bank", 9: "bank"}
ROWS = (
    [
        {"key": f"T{n:03}", "name": "Twin", "kind": KINDS.get(n, "company")}
        for n in range(20)
    ]
    + [{"key": f"N{n:03}", "name": "Namesake", "kind": "company"} for n in range(130)]
    + [
        {"key": f"S{n:03}", "name": f"Cobalt Ferry {n}", "kind": "company"}
        for n in range(60)
    ]
)


@pytest.fixture(scope="module")
def many():
    with Resolver.from_records(
        ROWS,
        id="key",
        name="name",
        entity_type=Column("kind"),
        namespace="co",
        warm=False,
    ) as resolver:
        yield resolver


def test_a_preference_settles_a_name_before_the_rerankers(many):
    looks = Rerank(lambda _: Reject())
    with many.variant(capabilities=[PreferTypes("fund"), looks]) as resolver:
        assert resolver.resolve("Twin").entity_id == "co/T007"
        assert resolver.bulk(values=["Twin"])[0].entity_id == "co/T007"
        assert looks.asked == []
        assert resolver.resolve("Twin", prefer_types=None).status.value == "no_match"


def test_the_limit_cuts_guesses_and_no_exact_match(many):
    looks = Rerank(lambda _: None, candidate_limit=5)
    with many.variant(capabilities=[looks]) as resolver:
        resolver.resolve("Namesake")
        assert len(looks.asked[-1].exact_matches) == 130
        resolver.suggest("Namesake")
        assert len(looks.asked[-1].exact_matches) == 130
        resolver.resolve("Cobalt Ferry")
        assert len(looks.asked[-1].candidates) == 5
    looks = Rerank(lambda q: range(len(q.candidates)))
    with many.variant(capabilities=[looks]) as resolver:
        result = resolver.resolve("Cobalt Ferry")
        assert len(looks.asked[-1].candidates) == 60
        assert ids(result) == [c.entity_id for c in looks.asked[-1].candidates[:-11:-1]]


def test_a_reranker_that_takes_out_lets_nothing_unseen_through(many):
    allowed = {"co/S000", "co/S059"}

    def only(question):
        return [0 if c.entity_id in allowed else None for c in question.candidates]

    with many.variant(capabilities=[Rerank(only, candidate_limit=5)]) as resolver:
        assert set(suggested(resolver, "Cobalt F", top_k=10)) <= allowed
    with many.variant(capabilities=[Rerank(only, candidate_limit=1000)]) as resolver:
        assert set(suggested(resolver, "Cobalt F", top_k=10)) == allowed

    # A choice that the filter did not see stands.
    chain = [
        Rerank(lambda q: Match(id=q.candidates[-1].entity_id), name="first"),
        Rerank(lambda q: [None], name="last", candidate_limit=1),
    ]
    with many.variant(capabilities=chain) as resolver:
        chosen = resolver.resolve("Cobalt Ferry").entity_id
        assert chosen == chain[0].asked[0].candidates[-1].entity_id
        assert chain[1].asked[0].candidates != chain[0].asked[0].candidates[-1:]


def test_a_preference_applies_to_what_the_rerankers_left(many):
    assert many.resolve("Twin", prefer_types="bank").is_ambiguous
    with many.variant(capabilities=[Rerank(without("co/T008"))]) as resolver:
        assert resolver.resolve("Twin", prefer_types="bank").entity_id == "co/T009"


def test_blocked_texts_and_codes_are_not_asked_in_any_method():
    rows = [{"id": n, "name": f"Ferry {n}", "reg": "88"} for n in "ab"]
    named = Exact("named", lambda qs: [None] * len(qs), overrides_stored=True)
    looks = Rerank(lambda _: Reject())
    with Resolver.from_records(
        rows, id="id", name="name", codes=["reg"], capabilities=[named, looks]
    ) as resolver:
        with pytest.raises(AmbiguousResolutionError):
            resolver.resolve("88", from_system="reg")
        [row] = resolver.bulk(values=["88"], from_system="reg", on_ambiguous="null")
        assert row.is_ambiguous
        for result in (
            resolver.resolve("unknown"),
            resolver.bulk(values=["unknown"])[0],
        ):
            assert result.reasons == (ReasonCode.SENTINEL_BLOCKED,)
        assert looks.asked == []


def test_every_candidate_of_search_is_passed_on(base):
    found = [
        Candidate(id=c, score=0.5 + n / 100)
        for n, c in enumerate(
            [NGA, NER, COD, COG, "country/FRA", "country/ESP", "country/PRT"]
        )
    ]
    looks = Rerank(choose(NGA))
    with base.variant(capabilities=[Inexact("near", fixed(found)), looks]) as resolver:
        result = resolver.resolve("qqzzxxyy")
    [question] = looks.asked
    assert {c.entity_id for c in question.candidates} == {c.id for c in found}
    assert result.entity_id == NGA
    assert result.score == 0.5


def test_a_question_describes_its_candidates(base):
    looks = Rerank(lambda _: None)
    with base.variant(capabilities=[looks]) as resolver:
        resolver.resolve("Zairre")
        [question] = looks.asked
        candidate = question.answer
        assert candidate is question.candidates[0]
        assert (candidate.canonical_name, candidate.matched_name) == (
            "Democratic Republic of the Congo",
            "the Zaire",
        )
        assert candidate.entity_type == "geo.country"
        assert candidate.entity.iso3 == "COD"
        assert question.exact_matches == ()
        assert not question.is_prefix
        resolver.suggest("congo")
        question = looks.asked[-1]
        assert question.is_prefix
        assert question.answer is None
        assert {COD, COG} <= {c.entity_id for c in question.exact_matches}
        assert question.candidates[0].entity.iso3
        assert {c.score for c in question.candidates} == {None}


@pytest.mark.parametrize(
    "answer",
    [
        lambda q: "1" * len(q.candidates),
        lambda q: ["1"] * len(q.candidates),
        lambda q: {c.entity_id: 1 for c in q.candidates},
        lambda q: {1},
        lambda q: [1],
        lambda q: [math.nan] * len(q.candidates),
        lambda _: itertools.count(),
        lambda q: list(q.candidates),
        lambda _: 0.5,
        lambda _: Match(id="country/FRA"),
        lambda _: Match(name="Congo"),
        lambda _: 1 / 0,
    ],
)
def test_an_invalid_answer_is_a_failure(base, answer, caplog):
    with (
        base.variant(capabilities=[Rerank(answer, name="mine")]) as resolver,
        caplog.at_level(logging.WARNING, logger="resolvekit"),
    ):
        results = resolver.bulk(values=["Congo", "France"], on_error="null")
        assert results[0].reasons == (ReasonCode.CAPABILITY_FAILED,)
        assert results[1].is_resolved
        assert "'mine'" in caplog.text
        # A typeahead shows the first order.
        assert suggested(resolver, "con") == suggested(base, "con")


def test_a_failure_that_repeats_logs_one_traceback(base, caplog):
    def down(question):
        raise ConnectionError("model server down")

    with base.variant(capabilities=[Rerank(down, name="mine")]) as resolver:
        for text in ("c", "co", "con"):
            assert suggested(resolver, text) == suggested(base, text)
    logged = [r for r in caplog.records if "'mine'" in r.getMessage()]
    assert [bool(r.exc_info) for r in logged] == [True, False, False]
    assert all("ConnectionError" in r.getMessage() for r in logged)


@pytest.mark.parametrize(
    "form", [np.array, iter, tuple], ids=["numpy", "iter", "tuple"]
)
def test_scores_can_come_in_any_ordered_form(base, form):
    scores = first(COG)
    with base.variant(capabilities=[Rerank(lambda q: form(scores(q)))]) as resolver:
        assert ids(resolver.resolve("Congo")) == [COG, COD]


def test_the_result_explains_the_rerankers_and_can_be_pickled(base):
    chain = [Rerank(first(COG), name="scores"), Rerank(lambda _: None, name="quiet")]
    picks = Rerank(lambda _: Match(id=COG, reason="ours"), name="picks")
    with base.variant(capabilities=[*chain, picks]) as resolver:
        [mention] = resolver.parse("Aid to Congo rose").entities
        for result in (
            resolver.resolve("Congo"),
            resolver.bulk(values=["Congo"])[0],
            mention.resolution,
        ):
            said = result.explain().capability_answers
            assert [line.split(":")[0] for line in said] == ["scores", "quiet", "picks"]
            assert f"{COG} (1)" in said[0]
            assert "ours" in said[2]
            assert result.explain().primary_source == "picks"
            copy = pickle.loads(pickle.dumps(result))
            assert reviewed(copy) == reviewed(result)
            assert result.candidates[0].entity is None


def test_suggest_applies_each_answer(base):
    plain = suggested(base, "con", top_k=5)
    last = plain[-1]
    for function, expected in [
        (first(last), None),
        (choose(last), [last, *plain[:-1]]),
        (lambda _: Reject(), plain),
    ]:
        with base.variant(capabilities=[Rerank(function)]) as resolver:
            found = suggested(resolver, "con", top_k=5)
        assert len(found) == 5
        if expected is not None:
            assert found == expected
    # In a resolver with two domains, both have a name that starts with "con".
    reject = ForDomain("geo", [Rerank(lambda _: Reject())])
    with base.variant(capabilities=[reject]) as resolver:
        assert suggested(resolver, "con", top_k=5) == plain
    with base.variant(capabilities=[Rerank(without(*plain[:2]))]) as resolver:
        found = suggested(resolver, "con", top_k=5)
        assert found[:3] == plain[2:]
        assert len(found) == 5


def test_a_score_does_not_bring_a_worse_spelling_forward(base):
    # Guam is a wider miss than Belgium.
    with base.variant(capabilities=[Rerank(first("country/GUM"))]) as resolver:
        assert suggested(resolver, "belguim")[0] == "country/BEL"


def test_suggest_uses_a_late_reply_and_asks_no_other_reranker(base):
    plain = suggested(base, "con")

    def slow(question):
        time.sleep(1.1)
        return Match(id=plain[-1])

    with base.variant(capabilities=[Rerank(slow)]) as resolver:
        # The caller has waited for the reply.
        assert suggested(resolver, "con", timeout=1) == [plain[-1], *plain[:-1]]
    rerankers = [Rerank(slow), Rerank(without(plain[0]))]
    with (
        base.variant(capabilities=rerankers) as resolver,
        pytest.warns(ResolvekitWarning),
    ):
        assert suggested(resolver, "con", timeout=1) == plain


class Home(Capability):
    hint_keys = frozenset({"home"})
    candidate_limit = 1000

    def rerank(self, question):
        home = question.context.hints.get("home")
        return (
            None
            if home is None
            else [f":{home}:" in c.entity_id for c in question.candidates]
        )


def test_hints_reach_the_rerankers(both):
    with both.variant(capabilities=[Home()]) as resolver:
        context = {"hints": {"home": "NOR"}}
        assert ":NOR:" in suggested(resolver, "ministry of f", context=context)[0]
        assert suggested(resolver, "ministry of f") == suggested(both, "ministry of f")
        assert (
            ":NOR:" in ids(resolver.resolve("Ministry of Finance", context=context))[0]
        )
        rows = resolver.bulk(
            values=["Ministry of Finance"] * 2,
            context={"hints": {"home": np.array(["NOR", "CZE"])}},
        )
        assert [":NOR:" in ids(rows[0])[0], ":CZE:" in ids(rows[1])[0]] == [True, True]


def test_the_domain_org_reranks_the_bodies(both):
    ranker = Rerank(first("groups/UN"))
    with both.variant(capabilities=[ranker]) as resolver:
        found = resolver.suggest("unit", domain="org")
        assert found[0].entity_id == "groups/UN"
    assert all("geo" in question.domains for question in ranker.asked)


def test_an_exception_in_a_reranker_is_the_cause(both):
    def fail(question):
        raise OSError("no connection")

    with both.variant(capabilities=[Rerank(fail)]) as resolver:
        with pytest.raises(ResolutionError) as raised:
            resolver.require_id("Asian Developmnt Bnk")
        assert isinstance(raised.value.__cause__, OSError)


class Batches(Capability):
    batch_size = 2

    def __init__(self):
        self.calls = []

    def rerank_bulk(self, questions):
        self.calls.append([q.text for q in questions])
        return {q: Match(id=q.candidates[0].entity_id) for q in questions}


class SaysNothing(Capability):
    batch_size = 3

    def match_bulk(self, questions):
        return {}


def test_bulk_fills_the_batches_with_open_rows(base):
    values = ["Congo", "France", "Kenya", "Nigera", "Spain", "Zairre", "Congo"]
    values.append("Germny")
    # The batches of another method do not split those of the reranker.
    for others in ([], [SaysNothing()]):
        batches = Batches()
        with base.variant(capabilities=[*others, batches]) as resolver:
            found = resolver.bulk(values=values, to="iso3")
        assert batches.calls == [["Congo", "Nigera"], ["Zairre", "Germny"]]
        expected = ["COD", "FRA", "KEN", "NGA", "ESP", "COD", "COD", "DEU"]
        assert list(found) == expected


def test_a_question_can_be_built_for_a_test():
    found = tuple(
        CandidateSummary(entity_id=i, match_tier=MatchTier.EXACT_NAME)
        for i in (COG, COD)
    )
    question = Question("Congo", candidates=found)
    assert question.exact_matches == found
    assert question == Question("Congo", candidates=found)
    others = [
        Question("Congo", candidates=found[::-1]),
        Question("Congo", candidates=found, answer=found[0]),
        Question("Congo", candidates=found, is_prefix=True),
    ]
    assert len({question, *others}) == 4
