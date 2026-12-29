"""Custom matchers in bulk()."""

import csv
import time

import numpy as np
import pandas as pd
import polars as pl
import pytest

import resolvekit as rk
import resolvekit.pandas
import resolvekit.polars
from resolvekit import Resolver
from resolvekit.capabilities import DefaultMatching, Match, Matcher, Reject
from resolvekit.core.errors import ResolutionError, UnknownCodeSystemError
from resolvekit.core.model import MatchTier, ReasonCode, ResolutionStatus
from resolvekit.core.model.crosswalk import Crosswalk
from resolvekit.specs import Column

ROWS = [
    {"key": "A17", "name": "Aster Marine", "reg": "777", "kind": "company"},
    {"key": "B28", "name": "Beetle Tools", "reg": "778", "kind": "fund"},
]


class Register:
    """A function that knows the texts in *known* and records each call."""

    def __init__(self, known=None, *, fails_on=(), delay=0.0):
        self.known = known or {}
        self.fails_on = set(fails_on)
        self.delay = delay
        self.calls = []

    def __call__(self, questions):
        texts = [question.text for question in questions]
        self.calls.append(texts)
        time.sleep(self.delay)
        if self.fails_on.intersection(texts):
            raise OSError("no connection")
        return [self.known.get(text, []) for text in texts]


def exact(function, **kwargs):
    return Matcher("register", function, evidence="exact", **kwargs)


def inexact(function, **kwargs):
    return Matcher("model", function, evidence="inexact", accept_from=0.8, **kwargs)


def catalogue(*matchers, **kwargs):
    return Resolver.from_records(
        ROWS,
        id="key",
        name="name",
        codes=["reg"],
        entity_type=Column("kind"),
        namespace="co",
        cache=False,
        warm=False,
        capabilities=[DefaultMatching(), *matchers],
        **kwargs,
    )


A17 = Match(id="co/A17")
B28 = Match(id="co/B28")


def ids(rows):
    return [row.entity_id for row in rows]


@pytest.mark.parametrize("kind", [exact, inexact])
def test_distinct_texts_are_sent_in_batches(kind):
    function = Register()
    texts = [f"zzqx {number}" for number in range(1000)]
    with catalogue(kind(function, batch_size=256)) as resolver:
        resolver.bulk(values=texts * 2)
    assert [len(call) for call in function.calls] == [256, 256, 256, 232]
    assert [text for call in function.calls for text in call] == texts


def test_only_texts_that_need_an_answer_are_sent():
    certain, guess = Register({"seen": [A17]}), Register()
    values = ["", None, "n/a", "listed", "ignored", "Aster Marine", "seen", "new"]
    crosswalk = Crosswalk.from_dict({"listed": "co/B28", "ignored": rk.IGNORE})
    with catalogue(exact(certain), inexact(guess)) as resolver:
        rows = resolver.bulk(values=values, crosswalk=crosswalk)
        assert ids(rows)[3:] == ["co/B28", None, "co/A17", "co/A17", None]
        assert certain.calls == [["Aster Marine", "seen", "new"]]
        assert guess.calls == [["new"]]

        certain.calls.clear()
        assert ids(resolver.bulk(values=["777"], from_system="reg")) == ["co/A17"]
        assert certain.calls == []


def test_rows_with_different_filters_are_different_questions():
    asked = []

    def by_type(questions):
        asked.append([(q.text, *q.context.entity_types, *q.domains) for q in questions])
        answers = {"company": [A17], "fund": Reject()}
        return [answers[kind] for _, kind, _ in asked[-1]]

    with catalogue(exact(by_type)) as resolver:
        rows = resolver.bulk(
            values=["both", "both", "one", "both"],
            context={
                "entity_types": pd.Series(
                    [["company"], ["fund"], ["company"], ["company"]]
                )
            },
        ).source
    assert asked == [
        [
            ("both", "company", "custom"),
            ("both", "fund", "custom"),
            ("one", "company", "custom"),
        ]
    ]
    assert [row.entity_id for row in rows] == ["co/A17", None, "co/A17", "co/A17"]
    assert rows[1].reasons == (ReasonCode.MATCHER_REJECTED,)


def test_a_rejected_value_goes_to_review_with_its_reason(tmp_path):
    function = Register({"Aster Marine": Reject()})
    with catalogue(exact(function)) as resolver:
        rows = resolver.bulk(values=["Aster Marine", "zzqx"])
    path = tmp_path / "review.csv"
    rows.to_review(path)
    with path.open(newline="", encoding="utf-8-sig") as file:
        review = {row["value"]: row for row in csv.DictReader(file)}
    assert review["Aster Marine"]["note"] == "matcher_rejected"
    assert review["Aster Marine"]["cand_1_id"] == "co/A17"
    assert review["zzqx"]["note"] == ""
    with pytest.warns(UserWarning):
        assert "Aster Marine" not in rows.to_crosswalk()


def test_a_text_is_stored_only_for_the_rows_whose_filters_allow_it():
    function = Register({"Aster Marine": [Match(id="co/B28", score=0.9)]})
    with catalogue(inexact(function)) as resolver:
        rows = resolver.bulk(
            values=["Aster Marine"] * 2,
            context={"entity_types": pd.Series([["company"], ["fund"]])},
        )
    assert function.calls == [["Aster Marine"]]
    assert ids(rows) == ["co/A17", "co/B28"]


def test_domain_restricts_the_answers():
    function = Register({"zzqx": [Match(code=("iso3", "KEN"))]})
    with Resolver.auto(
        domains=["geo", "org"],
        warm=False,
        capabilities=[DefaultMatching(), exact(function)],
    ) as resolver:
        assert ids(resolver.bulk(values=["zzqx"], domain="geo")) == ["country/KEN"]
        [row] = resolver.bulk(values=["zzqx"], domain="org").source
        assert row.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)


def test_a_failed_batch_fails_only_its_own_rows():
    function = Register({"a": [A17], "d": [B28]}, fails_on=["c"])
    values = ["a", "b", "c", "Aster Marine", "d", "c"]
    with catalogue(exact(function, batch_size=2)) as resolver:
        rows = resolver.bulk(values=values, on_error="null")
        failed = (ReasonCode.MATCHER_FAILED,)
        assert [row.status is ResolutionStatus.ERROR for row in rows.source] == [
            False,
            False,
            True,
            True,
            False,
            True,
        ]
        assert [rows.source[index].reasons for index in (2, 3, 5)] == [failed] * 3
        assert ids([rows.source[0], rows.source[4]]) == ["co/A17", "co/B28"]
        # A failed text is not sent again within the call.
        assert function.calls == [["a", "b"], ["c", "Aster Marine"], ["d"]]

        kept = resolver.bulk(
            values=values, to="name", on_no_match="null", on_error="keep"
        )
        assert kept == ["Aster Marine", None, "c", "Aster Marine", "Beetle Tools", "c"]
        with pytest.raises(ResolutionError):
            resolver.bulk(values=values)
        with pytest.raises(ResolutionError):
            resolver.bulk(values=values, on_error="raise")


@pytest.mark.parametrize("on_error", ["raise", "null", "keep"])
def test_an_unloaded_code_system_is_reported_whatever_the_policy(on_error):
    function = Register({"zzqx": [Match(code=("nope", "1"))]})
    with (
        catalogue(exact(function)) as resolver,
        pytest.raises(UnknownCodeSystemError),
    ):
        resolver.bulk(values=["zzqx"], on_error=on_error)


def test_matcher_time_is_not_charged_to_rows():
    function = Register({"zzqx": [A17]}, delay=0.4)
    with catalogue(exact(function), default_timeout=0.3) as resolver:
        assert resolver.resolve("zzqx").reasons == (ReasonCode.TIMEOUT,)
        assert ids(resolver.bulk(values=["zzqx", "Beetle Tools"])) == [
            "co/A17",
            "co/B28",
        ]
        rows = resolver.bulk(
            values=["zzqx"] * 2,
            context={"entity_types": pd.Series([["company"], ["fund"]])},
        )
        assert ids(rows) == ["co/A17", None]


@pytest.mark.parametrize(
    "context", [None, {"entity_types": pd.Series([["company"], ["fund"]])}]
)
def test_matcher_time_counts_towards_the_budget_of_the_call(context):
    function = Register({"zzqx": [A17]}, delay=0.4)
    with catalogue(exact(function, batch_size=1)) as resolver:
        rows = resolver.bulk(
            values=["zzqx", "Beetle Tools"],
            context=context,
            on_error="null",
            timeout=0.3,
        ).source
        assert [row.reasons for row in rows] == [(ReasonCode.TIMEOUT,)] * 2
        # No further batch is sent after the deadline.
        assert function.calls == [["zzqx"]]


@pytest.mark.parametrize("values", [[], [None]])
def test_a_budget_does_not_hide_an_unknown_country(values):
    with (
        Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        pytest.raises(ValueError, match="Nowhereland"),
    ):
        resolver.bulk(values=values, context={"country": "Nowhereland"}, timeout=30)


@pytest.mark.parametrize("default_timeout", [None, 30])
def test_a_country_name_in_the_context_filters_before_the_question(default_timeout):
    function = Register({"France": [Match(id="country/FRA", score=1)]})
    with Resolver.auto(
        domains=["geo"],
        warm=False,
        default_timeout=default_timeout,
        capabilities=[DefaultMatching(), inexact(function)],
    ) as resolver:
        rows = resolver.bulk(values=["France", "Kenya"], context={"country": "Kenya"})
        # France is outside Kenya, so its text has no stored owner.
        assert function.calls == [["France"]]
        assert rows.source[0].reasons != (ReasonCode.EXACT_NAME_MATCH,)
        assert ids(rows) == [None, "country/KEN"]


def test_a_row_that_cannot_be_prepared_reports_its_own_error():
    function = Register({"zzqx": [A17]})
    with catalogue(exact(function)) as resolver:
        rows = resolver.bulk(values=["zzqx", True], on_error="null").source
        assert rows[0].entity_id == "co/A17"
        assert rows[1].reasons == (ReasonCode.INVALID_INPUT_TYPE,)
        assert function.calls == [["zzqx"]]


def test_a_store_that_fails_for_one_row_leaves_the_others(monkeypatch):
    function = Register({"new": [Match(id="co/A17", score=0.9)]})
    with catalogue(inexact(function)) as resolver:
        runner = resolver._runner
        stored = runner.stored_text

        def flaky(query, context, **options):
            if query.raw_text == "broken":
                raise OSError("disk")
            return stored(query, context, **options)

        monkeypatch.setattr(runner, "stored_text", flaky)
        rows = resolver.bulk(values=["broken", "new"], on_error="null").source
    assert rows[0].reasons == (ReasonCode.INTERNAL_ERROR,)
    assert rows[1].entity_id == "co/A17"
    assert function.calls == [["new"]]


def test_every_way_to_call_bulk():
    function = Register({"zzqx": [A17]})
    values = ["zzqx", "Beetle Tools", "zzqx"]
    names = ["Aster Marine", "Beetle Tools", "Aster Marine"]
    with catalogue(exact(function)) as resolver, rk.override(resolver):
        calls = {
            "bulk": lambda: resolver.bulk(values=values, to="name"),
            "module": lambda: rk.bulk(values=values, to="name"),
            "view": lambda: resolver.to("name").bulk(values=values),
            "pandas": lambda: resolver.bulk(values=pd.Series(values), to="name"),
            "polars": lambda: resolver.bulk(values=pl.Series(values), to="name"),
            "numpy": lambda: resolver.bulk(values=np.array(values), to="name"),
            "pandas accessor": lambda: pd.Series(values).resolvekit.resolve(to="name"),
            "polars accessor": lambda: (
                pl.DataFrame({"x": values})
                .lazy()
                .select(pl.col("x").resolvekit.resolve(to="name"))
                .collect()["x"]
            ),
        }
        for name, call in calls.items():
            function.calls.clear()
            assert list(call()) == names, name
            assert function.calls == [["zzqx", "Beetle Tools"]], name


def test_suggestions_go_to_review_and_never_to_a_crosswalk(tmp_path):
    guess = Register({"near": [Match(id="co/A17", score=1)]})
    certain = Register({"sure": [B28]})
    with catalogue(exact(certain), inexact(guess)) as resolver:
        rows = resolver.bulk(values=["near", "sure"])
        assert rows.source[0].match_tier is MatchTier.SUGGESTED
        for min_tier in ("exact", None):
            path = tmp_path / "review.csv"
            rows.to_review(path, min_tier=min_tier)
            with path.open(newline="", encoding="utf-8-sig") as file:
                assert [row["value"] for row in csv.DictReader(file)] == ["near"]
            with pytest.warns(UserWarning):
                crosswalk = rows.to_crosswalk(min_tier=min_tier)
            assert "sure" in crosswalk
            assert "near" not in crosswalk


def test_an_explanation_uses_the_answers_of_the_batch():
    function = Register({"zzqx": [A17]})
    with catalogue(exact(function)) as resolver:
        rows = resolver.bulk(values=["zzqx", "Beetle Tools"]).source
        assert "register" in rows[0].explain().as_text()
        assert rows[1].explain().entity_id == "co/B28"
        assert len(function.calls) == 1
