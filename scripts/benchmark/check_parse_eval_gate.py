"""Parse eval regression gate for resolvekit precision and latency.

Reads ``benchmarks/results/parse_latest.json`` (produced by ``python -m benchmarks.parse``)
and ``benchmarks/parse_eval_gate.json`` (committed threshold). Exits non-zero if the gate
is pending, if resolvekit's mention-level precision or recall falls below its floor, or
if the results hold fewer rows than the gate was pinned on.

Latency gate (when ``max_p99_ms`` is pinned): the ceiling is enforced only when the
results have a non-null ``parse_p99_ms``. ``benchmarks.parse`` runs with
``measure_latency=False`` by default, as in CI, and then the gate warns on stderr and
passes. Precision, recall and the row count are always blocking.

Spelling gate (when the gate file has a ``spelling`` block): blocking. It covers
``parse(correct_spelling=True)`` and fails when a word that is only close to a
country name links, when recall on misspelt names falls below ``min_recall``,
when precision over the whole set falls below ``min_precision``, or when the
results hold fewer rows of either kind than the gate was pinned on.

Configuration: edit GateConfig directly in __main__ (no argparse).
Run: uv run python -m scripts.benchmark.check_parse_eval_gate
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = Path(__file__).parent.parent.parent


@dataclass(frozen=True, kw_only=True)
class GateConfig:
    """Paths for the parse eval gate check.

    Args:
        results_json: Path to the parse benchmark results JSON (parse_latest.json).
        gate_json: Path to the committed gate threshold file (parse_eval_gate.json).
    """

    results_json: Path = _REPO_ROOT / "benchmarks" / "results" / "parse_latest.json"
    gate_json: Path = _REPO_ROOT / "benchmarks" / "parse_eval_gate.json"


def _fail(msg: str) -> int:
    print(msg, file=sys.stderr)
    return 1


def _check_latency(*, gate_data: dict, results: dict) -> int:
    """Enforce the latency ceiling when max_p99_ms is pinned in the gate.

    A non-numeric or absent ``max_p99_ms`` skips the check. A missing measurement
    warns on stderr and passes, because CI does not measure latency.

    Returns 1 when the measured p99 is above the ceiling, else 0.
    """
    max_p99 = gate_data.get("max_p99_ms")
    if not isinstance(max_p99, (int, float)):
        return 0
    measured = (results.get("latency") or {}).get("parse_p99_ms")
    if measured is None:
        print(
            "parse latency gate WARNING: no parse_p99_ms in results "
            "(measure_latency=False) - latency not enforced",
            file=sys.stderr,
        )
        return 0
    if measured > max_p99:
        return _fail(
            f"parse latency gate FAILED: p99 {measured:.2f}ms > {max_p99:.2f}ms"
        )
    print(f"parse latency gate passed: p99 {measured:.2f}ms <= {max_p99:.2f}ms")
    return 0


def _check_spelling(*, gate_data: dict, results: dict) -> int:
    """Enforce the ``spelling`` block of the gate file, if it has one.

    Returns 0 when every check passes or the block is absent; 1 on failure,
    which includes results without a measurement.
    """
    gate = gate_data.get("spelling")
    if gate is None:
        return 0
    measured = results.get("spelling")
    if measured is None:
        return _fail("parse spelling gate FAILED: no spelling block in results")

    problems = []
    linked = measured["linked_near_miss"]
    if linked:
        links = ", ".join(f"{surface!r} -> {eid}" for surface, eid in linked)
        problems.append(f"ordinary words linked to a country: {links}")
    if measured["near_miss_rows"] < gate["near_miss_rows"]:
        problems.append(
            f"{measured['near_miss_rows']} near-miss rows, "
            f"expected at least {gate['near_miss_rows']}"
        )
    names = measured["true_positives"] + measured["false_negatives"]
    if names < gate["misspelt_names"]:
        problems.append(
            f"{names} misspelt names, expected at least {gate['misspelt_names']}"
        )
    if measured["recall"] < gate["min_recall"]:
        problems.append(
            f"recall on misspelt names {measured['recall']:.4f} "
            f"< {gate['min_recall']:.4f}"
        )
    if measured["precision_all_rows"] < gate["min_precision"]:
        problems.append(
            f"precision {measured['precision_all_rows']:.4f} "
            f"< {gate['min_precision']:.4f}"
        )
    if problems:
        return _fail("parse spelling gate FAILED: " + "; ".join(problems))
    print(
        f"parse spelling gate passed: recall {measured['recall']:.4f} >= "
        f"{gate['min_recall']:.4f}, no near-miss word linked"
    )
    return 0


def check_gate(*, config: GateConfig) -> int:
    """Return 0 if the parse results meet the committed limits, else 1.

    Returns non-zero when the gate is not yet pinned (``pending: true`` in the gate
    file), when results or gate files are missing, or when the row count, precision or
    recall falls below its limit. Those come first. Only when they pass are the
    spelling block (see ``_check_spelling``) and the latency ceiling (see
    ``_check_latency``) checked.

    Args:
        config: Paths to the results JSON and gate JSON files.

    Returns:
        0 on pass, 1 on failure or pending gate.
    """
    if not config.gate_json.exists():
        return _fail(f"parse eval gate: gate file not found at {config.gate_json}")

    gate_data = json.loads(config.gate_json.read_text())

    if gate_data.get("pending", False):
        return _fail(
            "parse eval gate not yet pinned — run the repin step: "
            "measure resolvekit on the curated parse eval set, set min_precision and "
            "min_recall to round(measured - 0.05, 2) and min_rows to the row count, "
            "then remove the pending key."
        )

    min_precision: float = gate_data["min_precision"]
    min_recall: float = gate_data["min_recall"]
    min_rows: int = gate_data["min_rows"]

    if not config.results_json.exists():
        return _fail(
            f"parse eval gate: results file not found at {config.results_json}"
        )

    results = json.loads(config.results_json.read_text())
    precision: float | None = results.get("precision")

    if precision is None:
        return _fail("parse eval gate: precision field missing from parse_latest.json")

    recall: float = results["recall"]
    rows: int = results["row_count"]

    problems = []
    if precision < min_precision:
        problems.append(f"precision {precision:.4f} < {min_precision:.4f}")
    if recall < min_recall:
        problems.append(f"recall {recall:.4f} < {min_recall:.4f}")
    if rows < min_rows:
        problems.append(f"{rows} rows, expected at least {min_rows}")
    if problems:
        return _fail("parse eval gate FAILED: " + "; ".join(problems))

    print(
        f"parse eval gate passed: precision {precision:.4f} >= {min_precision:.4f}, "
        f"recall {recall:.4f} >= {min_recall:.4f}, on {rows} rows"
    )

    return _check_spelling(gate_data=gate_data, results=results) or _check_latency(
        gate_data=gate_data, results=results
    )


if __name__ == "__main__":
    sys.exit(check_gate(config=GateConfig()))
