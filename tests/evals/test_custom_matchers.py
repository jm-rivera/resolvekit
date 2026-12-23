"""Evaluation of resolvers with custom matchers."""

import time
from dataclasses import replace
from pathlib import Path

import pytest

from resolvekit.capabilities import (
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    Match,
    Matcher,
)
from resolvekit.core.engine.multi_runner import MultiPackRunner
from resolvekit.evals import (
    Blocked,
    Case,
    Comparison,
    Dataset,
    InvalidInput,
    NoMatch,
    Report,
    Resolved,
    Status,
)
from tests.evals.conftest import companies

A17 = Resolved(pack_id="custom", entity_id="company/A17")
B28 = Resolved(pack_id="custom", entity_id="company/B28")


class Register:
    """Knows every text that starts with ``KX`` and records what it is asked."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.answer = A17.entity_id
        self.error: Exception | None = None

    def __call__(self, texts: list[str]) -> dict[str, list[Match]]:
        self.calls.append(texts)
        if self.error is not None:
            raise self.error
        return {t: [Match(id=self.answer)] for t in texts if t.startswith("KX")}


@pytest.fixture
def register():
    return Register()


@pytest.fixture
def matcher(register):
    return Matcher("register", register, evidence="exact", version="1")


def opened(matcher: Matcher, *matching):
    return companies(capabilities=[*(matching or [DefaultMatching()]), matcher])


def test_matchers_are_asked_in_batches_before_matching(register, matcher):
    cases = [Case(f"KX-{n}", expected=A17, id=n) for n in range(998)]
    cases += [
        Case("Tern Tools", expected=B28, id="stored"),
        Case("weather balloon", expected=NoMatch(), id="unknown"),
        # A repeated text is sent once, and the others are never sent.
        Case("KX-1", expected=A17, id="repeat"),
        Case("888", expected=B28, id="code", from_system="reg"),
        Case(" ", expected=InvalidInput(), id="blank"),
        Case(None, expected=InvalidInput(), id="null"),
        Case("n/a", expected=Blocked(), id="blocked"),
    ]
    with opened(matcher) as resolver:
        report = Dataset(cases=cases).evaluate(resolver)
    report.assert_passed()
    assert [len(texts) for texts in register.calls] == [256, 256, 256, 232]
    (use,) = report.matchers
    assert (use.name, use.calls, use.texts, use.reused) == ("register", 4, 1000, 0)
    used = {row.case_id for row in report.rows if row.observed.matchers}
    assert used == {*range(998), "repeat"}
    assert report.summary()["matchers"][0]["rows"] == 999
    assert Report.model_validate_json(report.to_json(full=True)) == report
    frame = report.to_pandas().set_index("case_id")
    assert frame.loc["repeat", "matchers"] == ["register"]


def test_an_evaluation_uses_its_own_answers_and_not_cached_ones(register, matcher):
    with opened(matcher) as resolver:
        assert resolver.resolve_id("KX-1") == A17.entity_id
        register.answer = B28.entity_id
        report = Dataset(cases=[Case("KX-1", expected=B28)]).evaluate(resolver)
    report.assert_passed()


def test_comparison_shares_the_answers_of_one_matcher_object(register, matcher):
    dataset = Dataset(
        cases=[
            Case("KX-1", expected=A17, id="known"),
            Case("Aster Marine", expected=A17, id="stored"),
        ]
    )
    with (
        opened(matcher) as baseline,
        opened(matcher, ExactMatching(), ConfidenceThreshold(0.5)) as candidate,
        candidate.snapshot() as snapshot,
        opened(replace(matcher, version="2")) as other,
    ):
        for arm in (candidate, snapshot):
            register.calls.clear()
            comparison = dataset.compare(baseline=baseline, candidate=arm)
            comparison.assert_no_regressions()
            assert register.calls == [["KX-1", "Aster Marine"]]
            (use,) = comparison.candidate.matchers
            assert (use.calls, use.texts, use.reused, use.seconds) == (0, 0, 2, 0)
            assert comparison.candidate.rows[0].observed.matchers == ("register",)
        register.calls.clear()
        dataset.compare(baseline=baseline, candidate=other)
        assert len(register.calls) == 2


def test_an_inexact_matcher_is_asked_only_what_the_other_arm_did_not_answer(register):
    def similar(texts):
        register.calls.append(texts)
        return {text: [Match(id=A17.entity_id, score=0.8)] for text in texts}

    matcher = Matcher("model", similar, evidence="inexact", accept_from=0.7)
    records = [
        {"key": "A17", "name": "Aster Marine", "alias": "Aster Boats", "reg": "777"}
    ]
    selection = [DefaultMatching(), matcher]
    with (
        companies(capabilities=selection) as full,
        companies(records, capabilities=selection) as small,
    ):
        # Only the small catalogue lacks "Tern Tools".
        Dataset(
            cases=[
                Case("zzqx", expected=A17, id=1),
                Case("Tern Tools", expected=B28, id=2),
            ]
        ).compare(baseline=full, candidate=small)
    assert register.calls == [["zzqx"], ["Tern Tools"]]


def test_a_failed_matcher_leaves_the_evidence_incomplete(register, matcher):
    register.error = ConnectionError("down")
    dataset = Dataset(cases=[Case("KX-1", expected=A17), Case("KX-2", expected=A17)])
    with opened(matcher) as baseline, opened(matcher) as candidate:
        comparison = dataset.compare(baseline=baseline, candidate=candidate)
    # The other arm reports the failure without asking again.
    assert len(register.calls) == 1
    for report in (comparison.baseline, comparison.candidate):
        for row in report.rows:
            assert row.passed is None
            assert row.observed.status is Status.ERROR
            assert row.observed.reasons == ("matcher_failed",)
            assert row.observed.matchers == ("register",)


def test_a_store_failure_is_reported_by_each_row(register, monkeypatch):
    matcher = Matcher("model", register, evidence="inexact", accept_from=0.7)

    stored_text = MultiPackRunner.stored_text
    reads = []

    def fail_twice(*args, **kwargs):
        reads.append(args)
        if len(reads) <= 2:
            raise OSError("disk")
        return stored_text(*args, **kwargs)

    monkeypatch.setattr(MultiPackRunner, "stored_text", fail_twice)
    dataset = Dataset(cases=[Case("KX-1", expected=A17), Case("KX-2", expected=A17)])
    with opened(matcher) as resolver:
        report = dataset.evaluate(resolver)
    assert [row.observed.status for row in report.rows] == [Status.ERROR] * 2
    # No row falls back to a call of its own.
    assert register.calls == []


def test_matcher_time_is_reported_and_not_charged_to_a_row(register):
    def slow(texts):
        time.sleep(0.6)
        return register(texts)

    matcher = Matcher("register", slow, evidence="exact")
    with opened(matcher) as resolver:
        # Build the indexes first, so that the budget covers one lookup.
        resolver.resolve("Aster Marine")
        report = Dataset(cases=[Case("KX-1", expected=A17, timeout=0.5)]).evaluate(
            resolver
        )
    assert report.rows[0].passed
    assert report.matchers[0].seconds >= 0.5


def test_reports_without_matchers_keep_their_format():
    path = Path(__file__).parents[1] / "fixtures/evals/report_without_matchers.json"
    saved = path.read_text(encoding="utf-8")
    report = Report.model_validate_json(saved)
    # This also checks the evidence ID, which covers the whole report.
    report.assert_passed()
    assert report.to_json(full=True) == saved.rstrip("\n")
    assert "matchers" not in report.summary()
    Comparison.from_reports(baseline=report, candidate=report).assert_no_regressions()
