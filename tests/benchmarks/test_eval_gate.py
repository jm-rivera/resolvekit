"""Tests for the eval regression gate exit codes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.benchmark.check_eval_gate import GateConfig, check_gate


def _write_results(
    tmp_path: Path,
    *,
    accuracy: float,
    dataset: str,
    tool: str,
    row_count: int = 40,
    coverage: float = 1.0,
) -> Path:
    """Write a minimal latest.json with one tool result."""
    results = {
        "datasets": {dataset: {"row_count": row_count}},
        "tools": [
            {
                "dataset": dataset,
                "name": tool,
                "coverage": coverage,
                "metrics": {
                    "accuracy": {"overall": accuracy},
                },
            }
        ],
    }
    p = tmp_path / "latest.json"
    p.write_text(json.dumps(results))
    return p


def _write_gate(
    tmp_path: Path,
    *,
    min_accuracy: float,
    pending: bool = False,
    dataset: str = "eval_geo",
    tool: str = "resolvekit",
) -> Path:
    data: dict = {
        "dataset": dataset,
        "tool": tool,
        "min_accuracy": min_accuracy,
        "min_rows": 40,
    }
    if pending:
        data["pending"] = True
    p = tmp_path / "eval_gate.json"
    p.write_text(json.dumps(data))
    return p


def test_check_gate_passes_when_above_threshold(tmp_path: Path) -> None:
    results = _write_results(
        tmp_path, accuracy=0.80, dataset="eval_geo", tool="resolvekit"
    )
    gate = _write_gate(tmp_path, min_accuracy=0.70)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 0


def test_check_gate_passes_when_exactly_at_threshold(tmp_path: Path) -> None:
    results = _write_results(
        tmp_path, accuracy=0.70, dataset="eval_geo", tool="resolvekit"
    )
    gate = _write_gate(tmp_path, min_accuracy=0.70)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 0


def test_check_gate_fails_when_below_threshold(tmp_path: Path) -> None:
    results = _write_results(
        tmp_path, accuracy=0.65, dataset="eval_geo", tool="resolvekit"
    )
    gate = _write_gate(tmp_path, min_accuracy=0.70)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 1


def test_check_gate_fails_when_tool_missing(tmp_path: Path) -> None:
    results_data = {"tools": []}
    results = tmp_path / "latest.json"
    results.write_text(json.dumps(results_data))
    gate = _write_gate(tmp_path, min_accuracy=0.70)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 1


def test_check_gate_fails_when_pending_with_low_accuracy(tmp_path: Path) -> None:
    results = _write_results(
        tmp_path, accuracy=0.0, dataset="eval_geo", tool="resolvekit"
    )
    gate = _write_gate(tmp_path, min_accuracy=0.0, pending=True)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 1


def test_check_gate_fails_when_pending_even_with_high_accuracy(tmp_path: Path) -> None:
    """A pending gate has no pinned threshold, so no accuracy passes it."""
    results = _write_results(
        tmp_path, accuracy=0.99, dataset="eval_geo", tool="resolvekit"
    )
    gate = _write_gate(tmp_path, min_accuracy=0.0, pending=True)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 1


def test_check_gate_fails_when_accuracy_missing(tmp_path: Path) -> None:
    results_data = {
        "tools": [
            {
                "dataset": "eval_geo",
                "name": "resolvekit",
                "metrics": {},
            }
        ]
    }
    results = tmp_path / "latest.json"
    results.write_text(json.dumps(results_data))
    gate = _write_gate(tmp_path, min_accuracy=0.70)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 1


@pytest.mark.parametrize(
    "measured", [{"row_count": 39}, {"row_count": 80, "coverage": 0.4875}]
)
def test_check_gate_fails_when_too_few_rows_are_scored(
    tmp_path: Path, measured: dict
) -> None:
    results = _write_results(
        tmp_path, accuracy=1.0, dataset="eval_geo", tool="resolvekit", **measured
    )
    gate = _write_gate(tmp_path, min_accuracy=0.70)
    config = GateConfig(results_json=results, gate_json=gate)
    assert check_gate(config=config) == 1


def test_check_gate_stops_when_the_gate_has_no_row_count(tmp_path: Path) -> None:
    results = _write_results(
        tmp_path, accuracy=1.0, dataset="eval_geo", tool="resolvekit"
    )
    gate = _write_gate(tmp_path, min_accuracy=0.70)
    data = json.loads(gate.read_text())
    del data["min_rows"]
    gate.write_text(json.dumps(data))
    with pytest.raises(KeyError, match="min_rows"):
        check_gate(config=GateConfig(results_json=results, gate_json=gate))


def test_gate_config_defaults_to_repo_paths() -> None:
    config = GateConfig()
    assert "benchmarks" in str(config.results_json)
    assert "benchmarks" in str(config.gate_json)
