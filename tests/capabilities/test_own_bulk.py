"""Custom capabilities in bulk()."""

import csv

import numpy as np
import pandas as pd
import polars as pl
import pytest

import resolvekit as rk
import resolvekit.pandas
import resolvekit.polars
from resolvekit import Resolver
from resolvekit._core.errors import ResolutionError, UnknownCodeSystemError
from resolvekit._core.model import MatchTier, ReasonCode, ResolutionStatus
from resolvekit.capabilities import (
    Corrections,
    DefaultMatching,
    ForDomain,
    Match,
    Reject,
)
from resolvekit.specs import Column
from tests.capabilities.helpers import Exact, Function, Inexact, near

ROWS = [
    {"key": "A17", "name": "Aster Marine", "reg": "777", "kind": "company"},
    {"key": "B28", "name": "Beetle Tools", "reg": "778", "kind": "fund"},
]


def exact(function, **fields):
    return Exact("register", function, **fields)


def inexact(function, **fields):
    return Inexact("model", function, **fields)


def catalogue(*capabilities, **kwargs):
    return Resolver.from_records(
        ROWS,
        id="key",
        name="name",
        codes=["reg"],
        entity_type=Column("kind"),
        namespace="co",
        cache=False,
        warm=False,
        capabilities=[DefaultMatching(), *capabilities],
        **kwargs,
    )


A17 = Match(id="co/A17")
B28 = Match(id="co/B28")


def ids(rows):
    return [row.entity_id for row in rows]


@pytest.mark.parametrize("kind", [exact, inexact])
def test_distinct_texts_are_sent_in_batches(kind):
    function = Function()
    texts = [f"zzqx {number}" for number in range(1000)]
    with catalogue(kind(function, batch_size=256)) as resolver:
        resolver.bulk(values=texts * 2)
    assert [len(call) for call in function.calls] == [256, 256, 256, 232]
    assert [text for call in function.calls for text in call] == texts


def test_only_texts_that_need_an_answer_are_sent():
    certain, guess = Function({"seen": A17}), Function()
    values = ["", None, "n/a", "listed", "ignored", "Aster Marine", "seen", "new"]
    reviewed = Corrections({"listed": "co/B28", "ignored": Reject()})
    with catalogue(reviewed, exact(certain), inexact(guess)) as resolver:
        rows = resolver.bulk(values=values)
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
        answers = {"company": A17, "fund": Reject()}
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
    assert rows[1].reasons == (ReasonCode.CAPABILITY_REJECTED,)


def test_a_rejected_value_goes_to_review_with_its_reason(tmp_path):
    function = Function({"Aster Marine": Reject("closed")})
    path = tmp_path / "review.csv"
    with catalogue(exact(function)) as resolver:
        for values in (["Aster Marine", "zzqx"], ["zzqx", "Aster Marine"]):
            rows = resolver.bulk(values=values)
            rows.to_review(path)
            with path.open(newline="", encoding="utf-8-sig") as file:
                review = {row["value"]: row for row in csv.DictReader(file)}
            # A row that a person filled in would come first.
            assert list(review) == values
            assert (
                review["Aster Marine"]["match_reason"] == "capability_rejected: closed"
            )
            assert review["Aster Marine"]["cand_1_id"] == "co/A17"
            assert review["zzqx"]["match_reason"] == ""


def test_a_text_is_stored_only_for_the_rows_whose_filters_allow_it():
    function = Function({"Aster Marine": [near(0.9, id="co/B28")]})
    with catalogue(inexact(function)) as resolver:
        rows = resolver.bulk(
            values=["Aster Marine"] * 2,
            context={"entity_types": pd.Series([["company"], ["fund"]])},
        )
    assert function.calls == [["Aster Marine"]]
    assert ids(rows) == ["co/A17", "co/B28"]


def test_domain_restricts_the_answers():
    function = Function({"zzqx": Match(code=("iso3", "KEN"))})
    with Resolver.auto(
        domains=["geo", "org"],
        warm=False,
        capabilities=[DefaultMatching(), exact(function)],
    ) as resolver:
        assert ids(resolver.bulk(values=["zzqx"], domain="geo")) == ["country/KEN"]
        [row] = resolver.bulk(values=["zzqx"], domain="org").source
        assert row.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)
        [rule] = row.explain().applied_rules
        assert "The filter domain " in rule


def test_an_answer_outside_the_domain_of_its_capability_names_both():
    function = Function({"zzqx": Match(id="country/KEN"), "zzqy": Match(id="no/1")})
    with Resolver.auto(
        domains=["geo", "org"],
        warm=False,
        capabilities=[DefaultMatching(), ForDomain("org", [exact(function)])],
    ) as resolver:
        rows = resolver.bulk(["zzqx", "zzqy"], on_no_match="null").source
        unknown = (ReasonCode.CAPABILITY_UNKNOWN_ENTITY,)
        assert [row.reasons for row in rows] == [unknown, unknown]
        [rule] = rows[0].explain().applied_rules
        assert "register" in rule
        assert "'geo'" in rule
        assert "'org'" in rule
        assert rows[1].explain().applied_rules == []
        with pytest.raises(ResolutionError) as raised:
            resolver.bulk(["zzqx"], on_no_match="raise")
    assert rule in raised.value.hint


@pytest.mark.parametrize("text", ["France", "zzqx"])
def test_every_faulty_answer_is_in_the_hint(text):
    outside = exact(Function({text: Match(id="country/KEN")}))
    missing = Exact("typo", Function({text: Match(id="country/KENN")}))
    with Resolver.auto(
        domains=["geo", "org"],
        warm=False,
        capabilities=[DefaultMatching(), ForDomain("org", [outside]), missing],
    ) as resolver:
        [rule] = resolver.resolve(text).explain().applied_rules
        with pytest.raises(ResolutionError) as raised:
            resolver.require_id(text)
    assert "'geo'" in rule
    assert rule in raised.value.hint
    assert "country/KENN" in raised.value.hint


def test_a_failed_batch_fails_only_its_own_rows():
    function = Function({"a": A17, "d": B28}, fails_on=["c"])
    values = ["a", "b", "c", "Aster Marine", "d", "c"]
    with catalogue(exact(function, batch_size=2)) as resolver:
        rows = resolver.bulk(values=values, on_error="null")
        failed = (ReasonCode.CAPABILITY_FAILED,)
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


@pytest.mark.parametrize("kind", [Exact, Inexact])
def test_an_unloaded_code_system_fails_only_its_own_row(kind):
    unloaded = {"code": ("iso2", "KE")}
    answer = Match(**unloaded) if kind is Exact else [near(0.9, **unloaded)]
    values = ["zzqx", "Aster Marine"]
    with catalogue(kind("register", Function({"zzqx": answer}))) as resolver:
        failed, found = resolver.bulk(values=values, on_error="null").source
        assert failed.reasons == (ReasonCode.CAPABILITY_FAILED,)
        assert found.entity_id == "co/A17"
        with pytest.raises(ResolutionError) as raised:
            resolver.bulk(values=values, on_error="raise")
        for part in ("register", "iso2", "geo.countries"):
            assert part in raised.value.hint
        # The caller's own argument is still an error of the call.
        with pytest.raises(UnknownCodeSystemError):
            resolver.bulk(values=values, from_system="nope", on_error="null")


def test_capability_time_is_not_charged_to_rows():
    function = Function({"zzqx": A17}, delay=0.4)
    with catalogue(exact(function), default_timeout=0.3) as resolver:
        resolver.warm()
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
def test_capability_time_counts_towards_the_budget_of_the_call(context):
    function = Function({"zzqx": A17}, delay=0.4)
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
    function = Function({"France": [near(1, id="country/FRA")]})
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
    function = Function({"zzqx": A17})
    with catalogue(exact(function)) as resolver:
        rows = resolver.bulk(values=["zzqx", True], on_error="null").source
        assert rows[0].entity_id == "co/A17"
        assert rows[1].reasons == (ReasonCode.INVALID_INPUT_TYPE,)
        assert function.calls == [["zzqx"]]


def test_a_store_that_fails_for_one_row_leaves_the_others(monkeypatch):
    function = Function({"new": [near(0.9, id="co/A17")]})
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
    function = Function({"zzqx": A17})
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


def test_every_suggestion_goes_to_review(tmp_path):
    guess = Function({"near": [near(1, id="co/A17")]})
    certain = Function({"sure": B28})
    with catalogue(exact(certain), inexact(guess)) as resolver:
        rows = resolver.bulk(values=["near", "sure"])
        assert rows.source[0].match_tier is MatchTier.SUGGESTED
        for min_tier in ("exact", None):
            path = tmp_path / "review.csv"
            rows.to_review(path, min_tier=min_tier)
            with path.open(newline="", encoding="utf-8-sig") as file:
                assert [row["value"] for row in csv.DictReader(file)] == ["near"]


def test_an_explanation_uses_the_answers_of_the_batch():
    function = Function({"zzqx": A17})
    with catalogue(exact(function)) as resolver:
        rows = resolver.bulk(values=["zzqx", "Beetle Tools"]).source
        assert "register" in rows[0].explain().as_text()
        assert rows[1].explain().entity_id == "co/B28"
        assert len(function.calls) == 1
