"""Tests for the public calibration and resolver functions."""

from __future__ import annotations

import random

import pytest

from resolvekit.calibration.dataset import LabeledExample
from resolvekit.calibration.train import query_stratified_split


def _make_examples(n_pos: int, n_neg: int) -> list[LabeledExample]:
    examples: list[LabeledExample] = []
    for i in range(n_pos):
        examples.append(
            LabeledExample(
                query_text=f"query_pos_{i}",
                expected_entity_id=f"country/P{i:03d}",
                domain="geo",
                source_adapter="synthetic",
                label=1,
                raw_score=0.9,
            )
        )
    for i in range(n_neg):
        examples.append(
            LabeledExample(
                query_text=f"query_neg_{i}",
                expected_entity_id=f"country/N{i:03d}",
                domain="geo",
                source_adapter="synthetic",
                label=0,
                raw_score=0.1,
            )
        )
    return examples


def test_query_stratified_split_is_public() -> None:
    """query_stratified_split is importable without the leading underscore."""
    # The import at module top is the check.
    assert callable(query_stratified_split)


def test_query_stratified_split_kwargs_only() -> None:
    examples = _make_examples(10, 10)
    rng = random.Random(0)
    with pytest.raises(TypeError):
        query_stratified_split(examples, 0.2, rng)  # type: ignore[call-arg]


def test_query_stratified_split_basic() -> None:
    """Split partitions all examples and produces both classes in train."""
    examples = _make_examples(20, 20)
    rng = random.Random(42)
    train, eval_ = query_stratified_split(examples=examples, eval_split=0.2, rng=rng)

    assert len(train) + len(eval_) == len(examples)
    train_labels = {e.label for e in train}
    assert 0 in train_labels and 1 in train_labels


def test_query_stratified_split_zero_eval() -> None:
    examples = _make_examples(5, 5)
    rng = random.Random(0)
    train, eval_ = query_stratified_split(examples=examples, eval_split=0.0, rng=rng)

    assert len(train) == len(examples)
    assert eval_ == []
