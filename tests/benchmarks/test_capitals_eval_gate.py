"""Tests for the accuracy gate on text in capitals."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from resolvekit import Resolver
from scripts.benchmark.check_capitals_eval_gate import (
    Counts,
    GateConfig,
    check_counts,
    check_gate,
    measure,
)

_LIMITS = {
    "place_names": 10,
    "acronyms": 5,
    "min_right": 6,
    "max_wrong": 2,
    "max_acronyms_matched": 1,
}
_AT_LIMITS = Counts(
    place_names=10, right=6, ambiguous=1, wrong=2, acronyms=5, acronyms_matched=1
)


def test_counts_at_the_limits_pass() -> None:
    assert check_counts(counts=_AT_LIMITS, limits=_LIMITS) == []


@pytest.mark.parametrize(
    "change",
    [
        {"right": 5},
        {"wrong": 3},
        {"acronyms_matched": 2},
        {"place_names": 9},
        {"acronyms": 4},
    ],
)
def test_one_count_past_its_limit_fails(change: dict[str, int]) -> None:
    counts = replace(_AT_LIMITS, **change)
    assert len(check_counts(counts=counts, limits=_LIMITS)) == 1


def test_missing_gate_file_fails(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        check_gate(config=GateConfig(gate_json=tmp_path / "missing.json"))


def test_measure_counts_each_kind_of_answer() -> None:
    """A group such as NATO is no place, and a country is one."""
    with Resolver.from_modules(
        module_ids=["geo.countries", "geo.continental_unions"]
    ) as resolver:
        counts = measure(
            resolver=resolver,
            place_names=[
                ("KENYA", ("country/KEN",)),
                ("FRANCE", ("country/KEN",)),
                ("CONGO", ("country/COG",)),
                ("ZXCVBNM", ("country/KEN",)),
            ],
            acronyms=["NATO", "KENYA", "ZXCVBNM"],
        )
    assert counts == Counts(
        place_names=4, right=1, ambiguous=1, wrong=1, acronyms=3, acronyms_matched=1
    )
