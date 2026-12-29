"""Tests for the ParseAdapter protocol and run_parse_eval_adapter."""

from __future__ import annotations

import pytest

from benchmarks.parse.loader import GoldSpan, ParseEvalRow
from benchmarks.parse.metrics import PredSpan
from benchmarks.parse.runner import (
    ParseAdapter,
    ResolverParseAdapter,
    run_parse_eval,
    run_parse_eval_adapter,
)


def _gold(start: int, end: int, eid: str | None = "country/KEN") -> GoldSpan:
    return GoldSpan(start=start, end=end, expected_id=eid, entity_type="geo.country")


def _pred(start: int, end: int, eid: str | None = "country/KEN") -> PredSpan:
    return PredSpan(start=start, end=end, entity_id=eid, entity_type="geo.country")


def _row(text: str, *gold_spans: GoldSpan, row_id: str = "r0") -> ParseEvalRow:
    return ParseEvalRow(
        row_id=row_id,
        text=text,
        language="en",
        gold_spans=tuple(gold_spans),
    )


class _FixedAdapter:
    """Adapter that returns a preset prediction regardless of input text."""

    def __init__(self, preds: list[PredSpan]) -> None:
        self._preds = preds

    def predict(self, text: str) -> list[PredSpan]:
        return list(self._preds)


def test_stub_adapter_conforms_to_protocol():
    assert isinstance(_FixedAdapter([]), ParseAdapter)


def test_adapter_exact_match():
    rows = [_row("Kenya", _gold(0, 5, "country/KEN"))]
    adapter = _FixedAdapter([_pred(0, 5, "country/KEN")])

    report = run_parse_eval_adapter(adapter=adapter, rows=rows)

    assert report.metrics.true_positives == 1
    assert report.metrics.false_positives == 0
    assert report.metrics.false_negatives == 0
    assert report.metrics.precision == pytest.approx(1.0)
    assert report.metrics.recall == pytest.approx(1.0)
    assert report.metrics.f1 == pytest.approx(1.0)
    assert report.row_count == 1
    # run_parse_eval_adapter never records latency
    assert report.latency is None


def test_adapter_false_positive():
    rows = [_row("no mentions here")]
    adapter = _FixedAdapter([_pred(0, 5, "country/NGA")])

    report = run_parse_eval_adapter(adapter=adapter, rows=rows)

    assert report.metrics.true_positives == 0
    assert report.metrics.false_positives == 1
    assert report.metrics.false_negatives == 0


def test_adapter_false_negative():
    rows = [_row("Kenya", _gold(0, 5, "country/KEN"))]
    adapter = _FixedAdapter([])

    report = run_parse_eval_adapter(adapter=adapter, rows=rows)

    assert report.metrics.true_positives == 0
    assert report.metrics.false_positives == 0
    assert report.metrics.false_negatives == 1


def test_adapter_multi_row_aggregation():
    row1 = _row("Kenya", _gold(0, 5, "country/KEN"), row_id="r1")
    row2 = _row("Somalia", _gold(0, 7, "country/SOM"), row_id="r2")

    # Adapter: correctly predicts Kenya but misses Somalia.
    class _SelectiveAdapter:
        def predict(self, text: str) -> list[PredSpan]:
            if "Kenya" in text:
                return [_pred(0, 5, "country/KEN")]
            return []

    report = run_parse_eval_adapter(adapter=_SelectiveAdapter(), rows=[row1, row2])

    assert report.metrics.true_positives == 1
    assert report.metrics.false_negatives == 1
    assert report.row_count == 2


def test_resolver_adapter_scores_identically_to_run_parse_eval(
    parse_geo_resolver,
):
    """ResolverParseAdapter scores match a direct run_parse_eval.

    Both call resolver.parse(), so the metrics must be identical.
    """
    from benchmarks.parse.loader import GoldSpan, ParseEvalRow

    rows = [
        ParseEvalRow(
            row_id="r0",
            text="Kenya and Somalia",
            language="en",
            gold_spans=(
                GoldSpan(
                    start=0, end=5, expected_id="country/KEN", entity_type="geo.country"
                ),
                GoldSpan(
                    start=10,
                    end=17,
                    expected_id="country/SOM",
                    entity_type="geo.country",
                ),
            ),
        ),
    ]

    report_direct = run_parse_eval(
        resolver=parse_geo_resolver,
        rows=rows,
        measure_latency=False,
    )

    adapter = ResolverParseAdapter(parse_geo_resolver)
    report_adapter = run_parse_eval_adapter(adapter=adapter, rows=rows)

    m_direct = report_direct.metrics
    m_adapter = report_adapter.metrics

    assert m_direct.true_positives == m_adapter.true_positives
    assert m_direct.false_positives == m_adapter.false_positives
    assert m_direct.false_negatives == m_adapter.false_negatives
    assert m_direct.precision == pytest.approx(m_adapter.precision)
    assert m_direct.recall == pytest.approx(m_adapter.recall)
    assert m_direct.f1 == pytest.approx(m_adapter.f1)
    assert m_direct.nil_correct == m_adapter.nil_correct
    assert m_direct.nil_total == m_adapter.nil_total

    assert report_direct.latency is None
    assert report_adapter.latency is None
