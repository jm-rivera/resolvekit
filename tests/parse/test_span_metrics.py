"""Unit tests for benchmarks.parse.metrics.span_metrics."""

from __future__ import annotations

import pytest

from benchmarks.parse.loader import GoldSpan
from benchmarks.parse.metrics import PredSpan, aggregate_results, span_metrics


def _gold(start: int, end: int, eid: str | None = "country/KEN") -> GoldSpan:
    return GoldSpan(start=start, end=end, expected_id=eid, entity_type="country")


def _pred(start: int, end: int, eid: str | None = "country/KEN") -> PredSpan:
    return PredSpan(start=start, end=end, entity_id=eid, entity_type="country")


def test_exact_match_one_tp():
    g = [_gold(0, 5)]
    p = [_pred(0, 5)]
    r = span_metrics(predictions=p, gold=g)

    assert r.true_positives == 1
    assert r.false_positives == 0
    assert r.false_negatives == 0
    assert r.precision == pytest.approx(1.0)
    assert r.recall == pytest.approx(1.0)
    assert r.f1 == pytest.approx(1.0)
    assert r.boundary_exact_rate == pytest.approx(1.0)


def test_boundary_off_by_one_is_tp_not_boundary_exact():
    """A prediction shifted by one still overlaps, so it is a TP, not boundary-exact."""
    g = [_gold(0, 5)]  # "Kenya"
    p = [_pred(1, 6)]
    r = span_metrics(predictions=p, gold=g)

    assert r.true_positives == 1
    assert r.false_positives == 0
    assert r.false_negatives == 0
    assert r.boundary_exact_rate == pytest.approx(0.0)


def test_boundary_no_overlap_is_fp_and_fn():
    g = [_gold(0, 5)]  # "Kenya"
    p = [_pred(10, 15)]
    r = span_metrics(predictions=p, gold=g)

    assert r.true_positives == 0
    assert r.false_positives == 1
    assert r.false_negatives == 1
    assert r.precision == pytest.approx(0.0)
    assert r.recall == pytest.approx(0.0)
    assert r.f1 == pytest.approx(0.0)
    assert r.boundary_exact_rate == pytest.approx(0.0)


def test_missing_prediction_is_fn():
    g = [_gold(0, 5)]
    p: list[PredSpan] = []
    r = span_metrics(predictions=p, gold=g)

    assert r.true_positives == 0
    assert r.false_positives == 0
    assert r.false_negatives == 1
    assert r.precision == pytest.approx(0.0)
    assert r.recall == pytest.approx(0.0)


def test_spurious_prediction_is_fp():
    g: list[GoldSpan] = []
    p = [_pred(0, 5)]
    r = span_metrics(predictions=p, gold=g)

    assert r.true_positives == 0
    assert r.false_positives == 1
    assert r.false_negatives == 0
    assert r.precision == pytest.approx(0.0)
    # Recall is 0/0, which is 0.0 by convention
    assert r.recall == pytest.approx(0.0)


def test_spurious_and_missing():
    g = [_gold(0, 5, eid="country/KEN")]
    p = [_pred(0, 5, eid="country/NGA")]  # wrong entity
    r = span_metrics(predictions=p, gold=g)

    assert r.true_positives == 0
    assert r.false_positives == 1
    assert r.false_negatives == 1


def test_nil_gold_correctly_unlinked():
    g = [_gold(10, 20, eid=None)]  # NIL span
    p: list[PredSpan] = []
    r = span_metrics(predictions=p, gold=g)

    assert r.true_positives == 0
    assert r.false_positives == 0
    assert r.false_negatives == 0
    assert r.nil_correct_rate == pytest.approx(1.0)


def test_nil_gold_wrongly_linked_is_fp():
    g = [_gold(0, 10, eid=None)]  # NIL span
    p = [_pred(0, 10, eid="country/NGA")]  # links the NIL region
    r = span_metrics(predictions=p, gold=g)

    assert r.true_positives == 0
    assert r.false_positives == 1
    assert r.nil_correct_rate == pytest.approx(0.0)


def test_empty_input_returns_zeros_not_nan():
    r = span_metrics(predictions=[], gold=[])

    assert r.precision == pytest.approx(0.0)
    assert r.recall == pytest.approx(0.0)
    assert r.f1 == pytest.approx(0.0)
    assert r.boundary_exact_rate == pytest.approx(0.0)
    assert r.nil_correct_rate == pytest.approx(1.0)
    assert r.true_positives == 0
    assert r.false_positives == 0
    assert r.false_negatives == 0

    import math

    assert not math.isnan(r.precision)
    assert not math.isnan(r.recall)
    assert not math.isnan(r.f1)


def test_multi_span_partial_match():
    g = [_gold(0, 5, "country/KEN"), _gold(10, 15, "country/NGA")]
    p = [_pred(0, 5, "country/KEN")]  # only Kenya predicted
    r = span_metrics(predictions=p, gold=g)

    assert r.true_positives == 1
    assert r.false_positives == 0
    assert r.false_negatives == 1
    assert r.precision == pytest.approx(1.0)
    assert r.recall == pytest.approx(0.5)
    assert r.f1 == pytest.approx(2 * 1.0 * 0.5 / (1.0 + 0.5))


def test_boundary_exact_rate_only_for_matched():
    """boundary_exact_rate is the fraction of TPs with exact offsets."""
    g = [_gold(0, 5, "country/KEN"), _gold(10, 15, "country/NGA")]
    p = [
        _pred(0, 5, "country/KEN"),  # exact match
        _pred(
            11, 15, "country/NGA"
        ),  # shifted start still overlaps, so a TP that is not exact
    ]
    r = span_metrics(predictions=p, gold=g)

    assert r.true_positives == 2
    assert r.false_positives == 0
    assert r.false_negatives == 0
    assert r.boundary_exact_rate == pytest.approx(0.5)


def test_no_gold_spans_nil_correct_rate_is_one():
    g = [_gold(0, 5, "country/KEN")]
    p = [_pred(0, 5, "country/KEN")]
    r = span_metrics(predictions=p, gold=g)
    assert r.nil_correct_rate == pytest.approx(1.0)


def test_nil_raw_counts_stored_per_row():
    g = [
        _gold(0, 5, eid=None),
        _gold(10, 15, eid=None),
        _gold(20, 25, eid=None),
    ]
    p = [_pred(10, 15, eid="country/KEN")]  # overlaps the second NIL span
    r = span_metrics(predictions=p, gold=g)

    assert r.nil_total == 3
    assert r.nil_correct == 2
    assert r.nil_correct_rate == pytest.approx(2 / 3)


def test_aggregate_nil_is_micro_not_macro():
    """aggregate_results micro-averages nil_correct_rate.

    The rows differ in nil_total (1 of 3 and 2 of 2), so the micro average (3/5)
    differs from the macro average (2/3).
    """
    import dataclasses

    row_a = span_metrics(
        predictions=[
            _pred(10, 15, eid="country/KEN"),  # overlaps the second NIL
            _pred(20, 25, eid="country/NGA"),  # overlaps the third NIL
        ],
        gold=[
            _gold(0, 5, eid=None),
            _gold(10, 15, eid=None),
            _gold(20, 25, eid=None),
        ],
    )
    row_b = span_metrics(
        predictions=[],
        gold=[
            _gold(30, 35, eid=None),
            _gold(40, 45, eid=None),
        ],
    )

    assert row_a.nil_correct == 1
    assert row_a.nil_total == 3
    assert row_b.nil_correct == 2
    assert row_b.nil_total == 2

    agg = aggregate_results(
        [
            dataclasses.replace(row_a, row_count=1),
            dataclasses.replace(row_b, row_count=1),
        ]
    )

    assert agg.nil_correct == 3
    assert agg.nil_total == 5
    assert agg.nil_correct_rate == pytest.approx(3 / 5)

    macro = (row_a.nil_correct_rate + row_b.nil_correct_rate) / 2
    assert abs(agg.nil_correct_rate - macro) > 0.01, (
        "micro and macro rates should differ for rows with unequal nil_total"
    )
