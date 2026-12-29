from __future__ import annotations

import pytest

from resolvekit.core.model import ReasonCode, ResolutionResult, ResolutionStatus
from resolvekit.evals import (
    Case,
    CheckResult,
    Comparison,
    Dataset,
    Evaluator,
    IncompleteEvidenceError,
    NoMatch,
    ParseCase,
    QualityError,
    Report,
    Resolved,
    Span,
    SuggestCase,
)
from tests.evals.conftest import RECORDS, companies

ASTER = Resolved(pack_id="custom", entity_id="company/A17")
TERN = Resolved(pack_id="custom", entity_id="company/B28")


def test_parse_matches_original_unicode_offsets_and_qualified_links():
    pytest.importorskip("ahocorasick_rs")
    text = "😀 Aster Boats joins Tern Tools."
    first = Span(start=2, end=13, identity=ASTER)
    second = Span(start=20, end=30, identity=TERN)
    exact = ParseCase(text, expected=[first, second])
    swapped = ParseCase(text, expected=[first, Span(start=20, end=30, identity=ASTER)])
    duplicated = ParseCase(text, expected=[first, first, second])

    with companies() as resolver:
        report = Dataset(cases=[exact]).evaluate(resolver)
        wrong = Dataset(cases=[swapped]).evaluate(resolver)
        one_to_one = Dataset(cases=[duplicated]).evaluate(resolver)
    report.assert_passed()
    assert Report.model_validate_json(report.to_json(full=True)) == report
    assert report.parse_metrics.detection.f1 == 1
    assert report.parse_metrics.linking.f1 == 1
    assert wrong.parse_metrics.detection.f1 == 1
    assert wrong.parse_metrics.linking.f1 == 0.5
    assert one_to_one.parse_metrics.detection.recall == pytest.approx(2 / 3)
    with pytest.raises(QualityError, match="expected spans"):
        wrong.assert_passed()


def test_explicit_nil_and_parse_failure_never_conflate(monkeypatch):
    pytest.importorskip("ahocorasick_rs")
    expected = [Span(start=0, end=11)]
    with companies() as resolver:
        needle = "Aster Boats"
        nil = Dataset(
            cases=[ParseCase(needle, expected=expected, confidence_threshold=1)]
        ).evaluate(resolver)
        nil.assert_passed()
        no_links = Dataset(
            cases=[ParseCase(needle, expected=[], confidence_threshold=1, nil="ignore")]
        ).evaluate(resolver)
        no_links.assert_passed()
        assert nil.parse_metrics.detection.recall == 1
        assert nil.parse_metrics.linking.precision is None

        def failed_link(*args, **kwargs):
            return ResolutionResult(
                status=ResolutionStatus.ERROR, reasons=(ReasonCode.STORE_ERROR,)
            )

        monkeypatch.setattr(resolver, "_resolve_one", failed_link)
        failed = Dataset(cases=[ParseCase(needle, expected=expected)]).evaluate(
            resolver
        )
    assert failed.parse_metrics.observed == 0
    with pytest.raises(IncompleteEvidenceError, match="store_error"):
        failed.assert_passed()


def test_suggestion_rank_and_negative_prefix_metrics():
    positive = SuggestCase("Aster B", expected=[ASTER], fuzzy="never", k=1)
    negative = SuggestCase("Aster B", expected=[], fuzzy="never", k=1, id="negative")
    miss = SuggestCase("untestable nonsense", expected=[TERN], fuzzy="never")
    with companies() as resolver:
        report = Dataset(cases=[positive, negative, miss]).evaluate(resolver)
    metrics = report.suggestion_metrics
    assert metrics.positive == 2 and metrics.negative == 1
    assert metrics.mean_reciprocal_rank == 0.5
    assert metrics.success_at[0].rate == 1
    assert metrics.false_suggestion_prefixes == 1
    assert metrics.false_suggestion_rate == 1
    assert metrics.unranked > 0
    assert report.rows[0].observed.suggestions[0].identity == ASTER


def test_entities_the_catalogue_lacks_count_as_misses():
    pytest.importorskip("ahocorasick_rs")
    checks = Dataset(
        cases=[
            ParseCase("Aster Boats", expected=[Span(start=0, end=11, identity=ASTER)]),
            ParseCase("Tern Tools", expected=[Span(start=0, end=10, identity=TERN)]),
            SuggestCase("Aster B", expected=[ASTER], fuzzy="never"),
            SuggestCase("Tern T", expected=[TERN], fuzzy="never"),
        ]
    )
    with companies(RECORDS[:1]) as resolver:
        report = checks.evaluate(resolver)
    assert (report.metrics.cases, report.metrics.correct) == (4, 2)
    parsed = report.parse_metrics
    assert (parsed.cases, parsed.observed) == (2, 2)
    assert parsed.detection.recall == parsed.linking.recall == 0.5
    suggested = report.suggestion_metrics
    assert (suggested.observed, suggested.positive) == (2, 2)
    assert suggested.mean_reciprocal_rank == suggested.success_at[0].rate == 0.5
    with pytest.raises(IncompleteEvidenceError, match=r"B28.*absent"):
        report.assert_passed()


def test_scalar_and_suggestion_timeouts_do_not_clear_gates():
    with companies() as resolver:
        report = Dataset(
            cases=[
                Case("Aster Boats", expected=NoMatch(), timeout=1e-13, id="scalar"),
                SuggestCase("Aster", expected=[], timeout=1e-13, id="prefix"),
            ]
        ).evaluate(resolver)
    assert report.metrics.errors == 2
    with pytest.raises(IncompleteEvidenceError, match=r"scalar.*timeout"):
        report.assert_passed()


def test_custom_checks_are_frozen_versioned_and_required():
    checks = [
        Evaluator("case-shape", "1", lambda case, _: case.input == "Aster Boats"),
        Evaluator(
            "reject",
            "1",
            lambda *_: CheckResult(passed=False, detail="quality condition"),
        ),
    ]
    case = Case("Aster Boats", expected=ASTER, id="lookup")
    with companies() as resolver:
        report = Dataset(cases=[case], evaluators=checks).evaluate(resolver)
        with pytest.raises(QualityError, match="quality condition"):
            report.assert_passed()
        assert Report.model_validate_json(report.to_json(full=True)) == report
        changed = Dataset(
            cases=[case],
            evaluators=[Evaluator("case-shape", "2", checks[0].check), checks[1]],
        )
        with pytest.raises(IncompleteEvidenceError, match="rules"):
            Comparison.from_reports(
                baseline=report, candidate=changed.evaluate(resolver)
            )

        def raises(*args):
            raise RuntimeError("private evaluator data")

        error = Dataset(
            cases=[case], evaluators=[Evaluator("fails", "1", raises)]
        ).evaluate(resolver)
    assert error.metrics.errors == 1
    assert "private evaluator data" not in repr(error)
    assert "private evaluator data" in error.to_json(full=True)
    with pytest.raises(IncompleteEvidenceError, match="evaluator 'fails' errored"):
        error.assert_passed()


@pytest.mark.parametrize("error_first", [False, True])
def test_evaluator_errors_dominate_failures_on_run_and_replay(error_first):
    calls = []

    def fail(case, _):
        calls.append(case.id)
        return False

    def error(case, _):
        calls.append(case.id)
        raise RuntimeError("unavailable")

    checks = [Evaluator("fail", "1", fail), Evaluator("error", "1", error)]
    if error_first:
        checks.reverse()
    with companies() as resolver:
        report = Dataset(
            cases=[Case("Aster Boats", expected=ASTER, id="lookup")],
            evaluators=checks,
        ).evaluate(resolver)
    assert report.rows[0].passed is None
    restored = Report.model_validate_json(report.to_json(full=True))
    with pytest.raises(IncompleteEvidenceError, match="evaluator 'error' errored"):
        restored.assert_passed()
    assert calls == ["lookup", "lookup"]


def test_calibration_only_covers_actual_calibrator_outputs():
    from resolvekit.calibration.models import PlattCalibrator

    with companies() as resolver:
        checks = Dataset(
            cases=[
                Case("Aster Boats", expected=ASTER),
                Case("Tern Tools", expected=ASTER),
            ]
        )
        uncalibrated = checks.evaluate(resolver)
        assert uncalibrated.calibration.score_coverage == 0
        assert uncalibrated.calibration.brier_score is None
        scorer = resolver._runner._runners["custom"]._scorer
        assert scorer is not None
        scorer._calibrator = PlattCalibrator(
            a=0.0, b=-1.3862943611198906, domain="custom", fit_n_samples=10
        )
        resolver.diagnostics.cache.clear()
        calibrated = Dataset(
            cases=[
                Case("Aster Boats", expected=ASTER),
                # An answer for an entity the catalogue lacks is a wrong answer.
                Case(
                    "Tern Tools",
                    expected=Resolved(pack_id="custom", entity_id="absent"),
                ),
                Case("777", from_system="reg", expected=ASTER),
            ]
        ).evaluate(resolver)
    assert calibrated.calibration.assignments == 3
    assert calibrated.calibration.scores == 2
    assert calibrated.calibration.score_coverage == pytest.approx(2 / 3)
    assert calibrated.calibration.brier_score == pytest.approx(0.34)
    assert calibrated.calibration.expected_calibration_error == pytest.approx(0.30)


def test_suggestion_infix_failure_is_kept_alongside_prefix_hits(monkeypatch):
    from contextlib import contextmanager
    from sqlite3 import OperationalError
    from unittest.mock import patch

    class FailingConnection:
        def execute(self, *_):
            raise OperationalError("private simulated failure")

    @contextmanager
    def failed_connection():
        yield FailingConnection()

    with companies() as resolver:
        store = resolver.store_for_domain("custom")
        # A backend may need a separate infix pass; SQLite's prefix index can
        # cover both without it in normal operation.
        monkeypatch.setattr(type(store), "_suggest_prefix_covers_infix", False)
        original = store._search_suggest_fts

        def failed_fts(*args, **kwargs):
            if kwargs["prefix"]:
                return original(*args, **kwargs)
            with patch.object(store, "_connection", failed_connection):
                return original(*args, **kwargs)

        monkeypatch.setattr(store, "_search_suggest_fts", failed_fts)
        checks = Dataset(
            cases=[
                SuggestCase("Aster B", expected=[ASTER], fuzzy="never", id="partial")
            ]
        )
        report = checks.evaluate(resolver)
    assert report.rows[0].observed.suggestions[0].identity == ASTER
    assert report.rows[0].observed.pack_failures == (("suggest", ("store_error",)),)
    with pytest.raises(IncompleteEvidenceError, match=r"partial.*store_error"):
        report.assert_passed()


def test_parse_keeps_incomplete_link_evidence_even_if_a_span_is_discarded(monkeypatch):
    from resolvekit.core.parse import detect

    pytest.importorskip("ahocorasick_rs")
    unresolved = ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS,
        reasons=(ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE,),
    )
    with companies() as resolver:
        monkeypatch.setattr(
            resolver, "_resolve_one", lambda *args, **kwargs: unresolved
        )
        monkeypatch.setattr(detect, "arbitrate_cross_pack", lambda linked: [])
        report = Dataset(
            cases=[
                ParseCase("Aster Boats", expected=[], id="discarded"),
            ]
        ).evaluate(resolver)
    assert not report.rows[0].observed.spans
    with pytest.raises(
        IncompleteEvidenceError, match=r"discarded.*ambiguous_incomplete_evidence"
    ):
        report.assert_passed()


def test_suggestion_absence_requires_an_active_domain():
    from resolvekit import Resolver
    from resolvekit.evals import Status

    checks = Dataset(
        cases=[
            SuggestCase("Fran", expected=[], domain="bogus", id="unknown"),
            SuggestCase("Fran", expected=[], domain=["geo", "bogus"], id="mixed"),
            SuggestCase("Fran", expected=[], domain=[], id="empty"),
            SuggestCase(
                "weather balloon", expected=[], domain="geo", id="known", fuzzy="never"
            ),
        ]
    )
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        report = checks.evaluate(resolver)
    assert report.resolver_id is not None
    assert [row.observed.status for row in report.rows] == [Status.ERROR] * 3 + [
        Status.SUGGESTED
    ]
    assert [row.passed for row in report.rows] == [None, None, None, True]
    with pytest.raises(IncompleteEvidenceError, match=r"unknown.*unknown_domain"):
        report.assert_passed()


def test_parse_and_suggest_capture_context_from_their_actual_lookup(monkeypatch):
    from datetime import date

    from resolvekit import Resolver
    from resolvekit.core.api.query import context as core_context

    supplied = {"country": "France", "as_of": "2022-10-01"}
    france = Resolved(pack_id="geo", entity_id="country/FRA")
    checks = Dataset(
        cases=[
            ParseCase(
                "France",
                expected=[Span(start=0, end=6, identity=france)],
                context=supplied,
            ),
            SuggestCase(
                "Fran", expected=[france], k=1, context=supplied, fuzzy="never"
            ),
        ]
    )
    calls = []
    lookup = core_context._resolve_country_name

    def track(name, resolver, deadline=None):
        calls.append(name)
        return lookup(name, resolver, deadline)

    monkeypatch.setattr(core_context, "_resolve_country_name", track)
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        report = checks.evaluate(resolver)
    report.assert_passed()
    assert calls == ["France", "France"]
    for row in report.rows:
        assert row.supplied_context == supplied
        assert row.observed.effective_context["country"] == "FR"
        assert row.observed.effective_context["as_of"] == date(2022, 10, 1)


def test_suggestion_deadline_distinguishes_latency_from_truncated_retrieval(
    monkeypatch,
):
    from types import SimpleNamespace

    from resolvekit.core.engine import runner
    from resolvekit.evals._execution import collections

    # Simulate expensive rendering after a completed search, and a deadline
    # crossing between exact hits and fuzzy retrieval in a separate call.
    clock = iter((0.0, 5.0, 6.0))
    monkeypatch.setattr(collections, "monotonic", lambda: next(clock))
    with companies() as resolver:
        complete = Dataset(
            cases=[SuggestCase("Aster B", expected=[ASTER], fuzzy="never", timeout=1)]
        ).evaluate(resolver)
        monkeypatch.setattr(
            runner, "time", SimpleNamespace(monotonic=lambda: float("inf"))
        )
        partial = Dataset(
            cases=[SuggestCase("Aster B", expected=[ASTER], fuzzy="always", timeout=1)]
        ).evaluate(resolver)
    assert not complete.rows[0].observed.pack_failures
    with pytest.raises(IncompleteEvidenceError, match="latency budget"):
        complete.assert_passed()
    assert partial.rows[0].observed.suggestions[0].identity == ASTER
    with pytest.raises(IncompleteEvidenceError, match="timeout"):
        partial.assert_passed()


def test_completed_parse_over_budget_keeps_links_and_records_latency(monkeypatch):
    pytest.importorskip("ahocorasick_rs")
    from resolvekit.core.parse import automaton
    from resolvekit.evals._execution import collections

    clock = iter((0.0, 5.0))
    span = Span(start=0, end=11, identity=ASTER)
    indexed = []

    def tick():
        indexed.append(len(automaton._AUTOMATON_CACHE))
        return next(clock)

    monkeypatch.setattr(collections, "monotonic", tick)
    with companies() as resolver:
        automaton._AUTOMATON_CACHE.clear()
        report = Dataset(
            cases=[ParseCase("Aster Boats", expected=[span], timeout=1)]
        ).evaluate(resolver)
    # The span index exists before the clock starts.
    assert indexed == [1, 1]
    observed = report.rows[0].observed
    assert observed.spans[0].identity == ASTER
    assert not observed.pack_failures
    with pytest.raises(IncompleteEvidenceError, match="latency budget"):
        report.assert_passed()


def test_parse_with_a_failed_lookup_is_indeterminate(monkeypatch):
    pytest.importorskip("ahocorasick_rs")
    from resolvekit.core.engine.interfaces import _TIMEOUT_RESULT

    with companies() as resolver:
        monkeypatch.setattr(
            resolver, "_resolve_one", lambda *_, **__: _TIMEOUT_RESULT.model_copy()
        )
        report = Dataset(
            cases=[
                ParseCase(
                    "Aster Boats", expected=[Span(start=0, end=11, identity=ASTER)]
                )
            ]
        ).evaluate(resolver)
    row = report.rows[0]
    assert row.passed is None
    assert not row.observed.spans
    assert row.observed.pack_failures == (("custom", ("timeout",)),)


def test_parse_warm_up_ignores_the_default_timeout(monkeypatch):
    pytest.importorskip("ahocorasick_rs")
    from resolvekit.core.parse import automaton
    from resolvekit.evals._execution import collections

    monotonic = collections.monotonic
    indexed = []

    def tick():
        indexed.append(len(automaton._AUTOMATON_CACHE))
        return monotonic()

    monkeypatch.setattr(collections, "monotonic", tick)
    with companies(default_timeout=1e-13) as resolver:
        automaton._AUTOMATON_CACHE.clear()
        report = Dataset(
            cases=[
                ParseCase(
                    "Aster Boats",
                    expected=[Span(start=0, end=11, identity=ASTER)],
                    timeout=60,
                )
            ]
        ).evaluate(resolver)
    # The warm-up built the span index before the case clock started.
    assert indexed[0] == 1
    report.assert_passed()


def test_nested_suggestion_isolates_context_and_retrieval_failures(monkeypatch):
    from resolvekit.core._retrieval_health import record_retrieval_failure

    with companies() as resolver:
        suggest = resolver._suggest_flow.suggest

        def nested(prefix, **kwargs):
            if prefix == "Aster B":
                resolver.suggest("Tern", context={"country": "DE"}, fuzzy="never")
            else:
                record_retrieval_failure(ReasonCode.STORE_ERROR)
            return suggest(prefix, **kwargs)

        monkeypatch.setattr(resolver._suggest_flow, "suggest", nested)
        case = SuggestCase(
            "Aster B", expected=[ASTER], context={"country": "FR"}, fuzzy="never"
        )
        report = Dataset(cases=[case]).evaluate(resolver)
    report.assert_passed()
    assert report.rows[0].observed.effective_context["country"] == "FR"


@pytest.mark.parametrize("operation", ["parse", "suggest"])
def test_collection_call_keeps_admission_during_country_lookup(monkeypatch, operation):
    from resolvekit import Resolver
    from resolvekit.core.api.query import context as core_context

    if operation == "parse":
        pytest.importorskip("ahocorasick_rs")
    lookup = core_context._resolve_country_name

    def close_during_lookup(name, resolver, deadline=None):
        resolver.close()
        return lookup(name, resolver, deadline)

    monkeypatch.setattr(core_context, "_resolve_country_name", close_during_lookup)
    context = {"country": "France"}
    case = (
        ParseCase("France", expected=[], context=context)
        if operation == "parse"
        else SuggestCase("Fran", expected=[], context=context, fuzzy="never")
    )
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        report = Dataset(cases=[case]).evaluate(resolver)
    observed = report.rows[0].observed
    assert observed.error_detail is None
    assert observed.effective_context["country"] == "FR"
    assert observed.spans if operation == "parse" else observed.suggestions
    # The admitted call completes. A later provenance check correctly fails.
    assert report.provenance_issue is not None


def test_collection_evaluation_cannot_bypass_public_overrides(monkeypatch):
    cases = [ParseCase("Aster Boats", expected=[]), SuggestCase("Aster B", expected=[])]
    with companies() as resolver:
        monkeypatch.setattr(resolver, "parse", lambda *args, **kwargs: None)
        monkeypatch.setattr(resolver, "suggest", lambda *args, **kwargs: [])
        report = Dataset(cases=cases).evaluate(resolver)
    for row, operation in zip(report.rows, ("parse", "suggest"), strict=True):
        assert row.passed is None
        assert f"standard Resolver.{operation}" in row.observed.error_detail


def test_ignored_nil_covers_ambiguous_mentions(monkeypatch):
    pytest.importorskip("ahocorasick_rs")
    tied = ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS, reasons=(ReasonCode.AMBIGUOUS_LOW_GAP,)
    )
    with companies() as resolver:
        monkeypatch.setattr(resolver, "_resolve_one", lambda *_, **__: tied)
        report = Dataset(
            cases=[
                ParseCase("Aster Boats", expected=[], nil="ignore", id="ignored"),
                ParseCase("Aster Boats", expected=[], id="required"),
            ]
        ).evaluate(resolver)
    assert [row.passed for row in report.rows] == [True, False]


def test_suggestion_budget_is_spent_even_on_a_repeated_clock_tick(monkeypatch):
    from resolvekit.core.api import resolver as resolver_module

    # At a small clock value the budget does not vanish through rounding.
    monkeypatch.setattr(resolver_module.time, "monotonic", lambda: 1e-6)
    with companies() as resolver:
        report = Dataset(
            cases=[SuggestCase("Aster", expected=[], timeout=1e-13)]
        ).evaluate(resolver)
    assert report.metrics.errors == 1
