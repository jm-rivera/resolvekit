"""The answers over the bundled packs match the recorded ones.

To record an intended change, see ``scripts/benchmark/record_answers.py``.
"""

from collections.abc import Iterator

import pytest

from resolvekit import Resolver
from scripts.benchmark import record_answers as recording

_REFRESH = "uv run python -m scripts.benchmark.record_answers --write"


@pytest.fixture(scope="module")
def resolvers() -> Iterator[dict[str, Resolver]]:
    with recording.open_resolvers() as opened:
        yield opened


@pytest.mark.parametrize("surface", recording.SURFACES)
def test_answers_are_unchanged(surface: str, resolvers: dict[str, Resolver]) -> None:
    if surface == "parse":
        pytest.importorskip("ahocorasick_rs")
    recorded = recording.load(surface)
    assert recorded, f"no recorded {surface} rows"
    current = recording.answer(surface, recorded, resolvers)

    problems = []
    if surface == "resolve":
        problems += recording.gate_failures(
            recording.load_gates(), recording.gate_counts(current)
        )
    if changes := recording.describe_changes(recorded, current):
        problems.append(f"{changes}\nIf intended, run: {_REFRESH}")
    if problems:
        pytest.fail("\n".join(problems), pytrace=False)


@pytest.mark.parametrize("gate", ["wrong_missing", "wrong_known", "correct_typo2"])
def test_a_worse_count_fails_its_gate(gate: str) -> None:
    baseline = recording.load_gates()
    worse = {name: dict(counts) for name, counts in baseline.items()}
    worse["both"][gate] += 1 if gate.startswith("wrong") else -1
    assert recording.gate_failures(baseline, baseline) == []
    assert len(recording.gate_failures(baseline, worse)) == 1
    assert recording.gate_failures(worse, baseline) == []
