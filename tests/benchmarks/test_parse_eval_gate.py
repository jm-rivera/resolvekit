"""Tests for the parse eval gate exit codes: precision, latency and spelling."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.benchmark.check_parse_eval_gate import GateConfig, check_gate


def _write_results(
    tmp_path: Path,
    *,
    precision: float,
    dataset: str = "eval_parse",
    parse_p99_ms: float | None = None,
    include_latency_block: bool = False,
) -> Path:
    """Write a minimal parse_latest.json, optionally with a ``latency`` block."""
    results: dict = {
        "precision": precision,
        "recall": 0.9,
        "f1": 0.9,
        "boundary_exact_rate": 1.0,
        "nil_correct_rate": 1.0,
        "true_positives": 10,
        "false_positives": 1,
        "false_negatives": 1,
        "row_count": 10,
        "dataset": dataset,
    }
    if include_latency_block:
        results["latency"] = {"parse_p99_ms": parse_p99_ms}
    p = tmp_path / "parse_latest.json"
    p.write_text(json.dumps(results))
    return p


def _write_gate(
    tmp_path: Path,
    *,
    min_precision: float,
    pending: bool = False,
    dataset: str = "eval_parse",
    tool: str = "resolvekit",
    max_p99_ms: float | None = None,
    latency_gate: str = "pending",
) -> Path:
    """Write a parse gate JSON file."""
    data: dict = {
        "dataset": dataset,
        "tool": tool,
        "min_precision": min_precision,
        "min_recall": 0.85,
        "min_rows": 10,
        "latency_gate": latency_gate,
    }
    if pending:
        data["pending"] = True
    if max_p99_ms is not None:
        data["max_p99_ms"] = max_p99_ms
    p = tmp_path / "parse_eval_gate.json"
    p.write_text(json.dumps(data))
    return p


def test_check_gate_passes_when_above_threshold(tmp_path: Path) -> None:
    results = _write_results(tmp_path, precision=0.95)
    gate = _write_gate(tmp_path, min_precision=0.92)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 0


def test_check_gate_passes_when_exactly_at_threshold(tmp_path: Path) -> None:
    results = _write_results(tmp_path, precision=0.92)
    gate = _write_gate(tmp_path, min_precision=0.92)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 0


def test_check_gate_fails_when_below_threshold(tmp_path: Path) -> None:
    results = _write_results(tmp_path, precision=0.85)
    gate = _write_gate(tmp_path, min_precision=0.92)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 1


def test_check_gate_fails_when_results_missing(tmp_path: Path) -> None:
    gate = _write_gate(tmp_path, min_precision=0.92)
    config = GateConfig(results_json=tmp_path / "nonexistent.json", gate_json=gate)
    assert check_gate(config=config) == 1


def test_check_gate_fails_when_gate_missing(tmp_path: Path) -> None:
    results = _write_results(tmp_path, precision=0.95)
    config = GateConfig(
        results_json=results, gate_json=tmp_path / "nonexistent_gate.json"
    )
    assert check_gate(config=config) == 1


def test_check_gate_fails_when_pending_with_low_precision(tmp_path: Path) -> None:
    results = _write_results(tmp_path, precision=0.0)
    gate = _write_gate(tmp_path, min_precision=0.0, pending=True)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 1


def test_check_gate_fails_when_pending_even_with_high_precision(tmp_path: Path) -> None:
    """A pending gate has no pinned threshold, so no precision passes it."""
    results = _write_results(tmp_path, precision=0.99)
    gate = _write_gate(tmp_path, min_precision=0.0, pending=True)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 1


def test_check_gate_fails_when_precision_missing(tmp_path: Path) -> None:
    results_data = {
        "recall": 0.9,
        "f1": 0.9,
        "dataset": "eval_parse",
    }
    results = tmp_path / "parse_latest.json"
    results.write_text(json.dumps(results_data))
    gate = _write_gate(tmp_path, min_precision=0.92)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 1


@pytest.mark.parametrize(
    ("change", "message"),
    [({"recall": 0.84}, "recall"), ({"row_count": 9}, "rows")],
)
def test_check_gate_fails_on_low_recall_or_few_rows(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], change: dict, message: str
) -> None:
    results = _write_results(tmp_path, precision=1.0)
    results.write_text(json.dumps(json.loads(results.read_text()) | change))
    gate = _write_gate(tmp_path, min_precision=0.92)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 1
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("key", ["min_recall", "min_rows"])
def test_check_gate_stops_when_the_gate_lacks_a_limit(tmp_path: Path, key: str) -> None:
    results = _write_results(tmp_path, precision=1.0)
    gate = _write_gate(tmp_path, min_precision=0.92)
    data = json.loads(gate.read_text())
    del data[key]
    gate.write_text(json.dumps(data))
    with pytest.raises(KeyError, match=key):
        check_gate(config=GateConfig(results_json=results, gate_json=gate))


def test_gate_config_defaults_to_repo_paths() -> None:
    config = GateConfig()
    assert "benchmarks" in str(config.results_json)
    assert "benchmarks" in str(config.gate_json)


def test_latency_gate_pending_does_not_fail_precision_gate(tmp_path: Path) -> None:
    results = _write_results(tmp_path, precision=0.95)
    gate = _write_gate(tmp_path, min_precision=0.92)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 0


def test_precision_pass_no_latency_key(tmp_path: Path) -> None:
    results = _write_results(tmp_path, precision=0.95)
    gate = _write_gate(tmp_path, min_precision=0.92)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 0


def test_latency_pass(tmp_path: Path) -> None:
    results = _write_results(
        tmp_path, precision=0.95, parse_p99_ms=80.0, include_latency_block=True
    )
    gate = _write_gate(tmp_path, min_precision=0.92, max_p99_ms=150.0)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 0


def test_latency_pending_skipped(tmp_path: Path) -> None:
    results = _write_results(tmp_path, precision=0.95)
    gate = _write_gate(tmp_path, min_precision=0.92, latency_gate="pending")
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 0


def test_latency_block_missing_when_pinned_warns_and_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A missing latency block warns and passes, because CI does not measure latency."""
    results = _write_results(tmp_path, precision=0.95)
    gate = _write_gate(tmp_path, min_precision=0.92, max_p99_ms=150.0)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 0
    captured = capsys.readouterr()
    assert "latency" in captured.err
    assert "WARNING" in captured.err


def test_latency_block_null_parse_p99_when_pinned(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A null parse_p99_ms (fewer than 20 samples, or not measured) warns and passes."""
    results = _write_results(
        tmp_path, precision=0.95, parse_p99_ms=None, include_latency_block=True
    )
    gate = _write_gate(tmp_path, min_precision=0.92, max_p99_ms=150.0)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 0
    captured = capsys.readouterr()
    assert "latency" in captured.err
    assert "WARNING" in captured.err


def test_latency_present_over_ceiling_fails(tmp_path: Path) -> None:
    """A measured p99 above max_p99_ms fails, as in a local run."""
    results = _write_results(
        tmp_path, precision=0.95, parse_p99_ms=200.0, include_latency_block=True
    )
    gate = _write_gate(tmp_path, min_precision=0.92, max_p99_ms=150.0)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 1


def test_precision_below_floor_still_fails(tmp_path: Path) -> None:
    results = _write_results(
        tmp_path, precision=0.85, parse_p99_ms=50.0, include_latency_block=True
    )
    gate = _write_gate(tmp_path, min_precision=0.92, max_p99_ms=150.0)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 1


# Spelling gate: parse(correct_spelling=True)

_SPELLING_GATE = {
    "min_recall": 0.8,
    "min_precision": 0.9,
    "misspelt_names": 20,
    "near_miss_rows": 10,
}
_SPELLING_RESULTS = {
    "recall": 0.9,
    "true_positives": 18,
    "false_negatives": 2,
    "near_miss_rows": 10,
    "linked_near_miss": [],
    "precision_all_rows": 0.95,
}


def _spelling_config(tmp_path: Path, measured: dict | None) -> GateConfig:
    results = _write_results(tmp_path, precision=0.95)
    gate = _write_gate(tmp_path, min_precision=0.92)
    gate.write_text(
        json.dumps({**json.loads(gate.read_text()), "spelling": _SPELLING_GATE})
    )
    if measured is not None:
        results.write_text(
            json.dumps({**json.loads(results.read_text()), "spelling": measured})
        )
    return GateConfig(results_json=results, gate_json=gate)


def test_spelling_gate_passes(tmp_path: Path) -> None:
    assert check_gate(config=_spelling_config(tmp_path, _SPELLING_RESULTS)) == 0


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"linked_near_miss": [["chifre", "country/CYP"]]}, "'chifre' -> country/CYP"),
        ({"recall": 0.79}, "recall on misspelt names"),
        ({"precision_all_rows": 0.89}, "precision"),
        ({"near_miss_rows": 9}, "near-miss rows"),
        ({"true_positives": 17}, "misspelt names, expected"),
    ],
)
def test_spelling_gate_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], change: dict, message: str
) -> None:
    config = _spelling_config(tmp_path, {**_SPELLING_RESULTS, **change})
    assert check_gate(config=config) == 1
    assert message in capsys.readouterr().err


def test_spelling_gate_fails_without_a_measurement(tmp_path: Path) -> None:
    assert check_gate(config=_spelling_config(tmp_path, None)) == 1


def test_committed_gate_covers_spelling() -> None:
    gate = json.loads(GateConfig().gate_json.read_text())["spelling"]
    assert set(gate) >= set(_SPELLING_GATE)
    assert gate["min_recall"] > 0
