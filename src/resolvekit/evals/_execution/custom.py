"""Versioned additional checks over immutable evaluation evidence."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from resolvekit.evals._inputs.collections import ParseCase, SuggestCase
from resolvekit.evals._inputs.resolution import Case
from resolvekit.evals._results.report import (
    CheckResult,
    EvaluatorObservation,
    Observation,
    Row,
    combine_verdict,
)

type EvaluationCase = Case | ParseCase | SuggestCase


@dataclass(frozen=True, slots=True)
class Evaluator:
    """A named and versioned required check implemented by a Python callable."""

    name: str
    version: str
    check: Callable[[EvaluationCase, Observation], CheckResult | bool]

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("custom evaluator name must be non-empty")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("custom evaluator version must be non-empty")
        if not callable(self.check):
            raise TypeError("custom evaluator check must be callable")


def apply_evaluators(
    case: EvaluationCase, row: Row, evaluators: tuple[Evaluator, ...]
) -> Row:
    if not evaluators:
        return row
    evaluations = []
    issues = list(row.issues)
    failures = []
    for evaluator in evaluators:
        try:
            result = evaluator.check(case, row.observed)
            if isinstance(result, bool):
                result = CheckResult(passed=result)
            if not isinstance(result, CheckResult):
                raise TypeError("custom evaluator must return bool or CheckResult")
            evaluations.append(
                EvaluatorObservation(
                    name=evaluator.name, version=evaluator.version, result=result
                )
            )
            if not result.passed:
                failures.append(
                    f"evaluator {evaluator.name!r} failed"
                    + (f" ({result.detail})" if result.detail else "")
                )
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            evaluations.append(
                EvaluatorObservation(
                    name=evaluator.name, version=evaluator.version, error_detail=detail
                )
            )
            issues.append(f"evaluator {evaluator.name!r} errored")
    reason = ". ".join((row.reason, *failures)) if failures else row.reason
    return row.model_copy(
        update={
            "evaluators": tuple(evaluations),
            "passed": combine_verdict(row.passed, evaluations),
            "reason": reason,
            "issues": tuple(issues),
        }
    )
