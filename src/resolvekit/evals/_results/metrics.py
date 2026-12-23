"""Metrics on detached parse, suggestion and calibrated scalar observations."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from resolvekit.calibration.evaluation import evaluate_calibration
from resolvekit.evals._execution.collections import (
    first_relevant,
    is_measurable,
    parse_spans,
)
from resolvekit.evals._inputs.collections import ParseExpectation, SuggestExpectation
from resolvekit.evals._inputs.resolution import Resolved
from resolvekit.evals._results.report import Status

if TYPE_CHECKING:
    from resolvekit.evals._results.report import Report


class _Metrics(BaseModel):
    model_config = ConfigDict(frozen=True)


class PrecisionRecall(_Metrics):
    """Micro-averaged quality with explicit prediction and label counts."""

    correct: int
    predicted: int
    expected: int

    @property
    def precision(self) -> float | None:
        return self.correct / self.predicted if self.predicted else None

    @property
    def recall(self) -> float | None:
        return self.correct / self.expected if self.expected else None

    @property
    def f1(self) -> float | None:
        denominator = self.predicted + self.expected
        return 2 * self.correct / denominator if denominator else None

    def summary(self) -> dict[str, int | float | None]:
        return {
            **self.model_dump(),
            "precision": self.precision,
            "recall": self.recall,
            "f1": self.f1,
        }


class ParseMetrics(_Metrics):
    """Exact-span detection and qualified linking measurements."""

    cases: int
    observed: int
    detection: PrecisionRecall
    linking: PrecisionRecall

    def summary(self) -> dict[str, object]:
        return {
            "cases": self.cases,
            "observed": self.observed,
            "detection": self.detection.summary(),
            "linking": self.linking.summary(),
        }


class SuccessAt(_Metrics):
    """Success at a fixed cutoff for positive prefixes configured with that cutoff."""

    k: int
    successes: int
    prefixes: int

    @property
    def rate(self) -> float | None:
        return self.successes / self.prefixes if self.prefixes else None


class SuggestMetrics(_Metrics):
    """Rank and negative-prefix measurements over observed suggestions."""

    cases: int
    observed: int
    positive: int
    negative: int
    false_suggestions: int
    false_suggestion_prefixes: int
    ranked: int
    unranked: int
    mean_reciprocal_rank: float | None
    success_at: tuple[SuccessAt, ...]

    @property
    def false_suggestion_rate(self) -> float | None:
        return self.false_suggestion_prefixes / self.negative if self.negative else None

    def summary(self) -> dict[str, object]:
        return {
            **self.model_dump(),
            "false_suggestion_rate": self.false_suggestion_rate,
            "success_at": [
                dict(**point.model_dump(), rate=point.rate) for point in self.success_at
            ],
        }


class ProbabilityMetrics(_Metrics):
    """Calibration of qualified scalar assignments with verified probabilities."""

    assignments: int
    scores: int
    brier_score: float | None
    expected_calibration_error: float | None

    @property
    def score_coverage(self) -> float | None:
        return self.scores / self.assignments if self.assignments else None

    def summary(self) -> dict[str, int | float | None]:
        return {**self.model_dump(), "score_coverage": self.score_coverage}


def parse_metrics(report: Report) -> ParseMetrics:
    cases = observed = 0
    detection = [0, 0, 0]
    linking = [0, 0, 0]
    for row in report.rows:
        expected = row.expected
        if not isinstance(expected, ParseExpectation):
            continue
        cases += 1
        if not is_measurable(expected, row.issues) or (
            row.observed.status is not Status.PARSED
        ):
            continue
        observed += 1
        spans = parse_spans(expected, row.observed)
        gold_spans = Counter((span.start, span.end) for span in expected.spans)
        predicted_spans = Counter((span.start, span.end) for span in spans)
        detection[0] += (gold_spans & predicted_spans).total()
        detection[1] += predicted_spans.total()
        detection[2] += gold_spans.total()
        gold_links = Counter(
            (span.start, span.end, span.identity)
            for span in expected.spans
            if span.identity is not None
        )
        predicted_links = Counter(
            (span.start, span.end, span.identity)
            for span in spans
            if span.identity is not None
        )
        linking[0] += (gold_links & predicted_links).total()
        linking[1] += predicted_links.total()
        linking[2] += gold_links.total()
    return ParseMetrics(
        cases=cases,
        observed=observed,
        detection=PrecisionRecall(
            correct=detection[0], predicted=detection[1], expected=detection[2]
        ),
        linking=PrecisionRecall(
            correct=linking[0], predicted=linking[1], expected=linking[2]
        ),
    )


def suggestion_metrics(report: Report) -> SuggestMetrics:
    cases = observed = negative = negative_with_hits = false_hits = 0
    quality: Counter[str] = Counter()
    reciprocal_ranks = []
    at_cutoff: dict[int, list[bool]] = defaultdict(list)
    for row in report.rows:
        expected = row.expected
        if not isinstance(expected, SuggestExpectation):
            continue
        cases += 1
        if not is_measurable(expected, row.issues) or (
            row.observed.status is not Status.SUGGESTED
        ):
            continue
        observed += 1
        suggestions = row.observed.suggestions
        quality.update(hit.ranking_quality for hit in suggestions)
        if expected.relevant:
            rank = first_relevant(expected, row.observed)
            reciprocal_ranks.append(1 / rank if rank else 0.0)
            at_cutoff[expected.k].append(rank is not None and rank <= expected.k)
        else:
            negative += 1
            negative_with_hits += bool(suggestions)
            false_hits += len(suggestions)
    positives = len(reciprocal_ranks)
    return SuggestMetrics(
        cases=cases,
        observed=observed,
        positive=positives,
        negative=negative,
        false_suggestions=false_hits,
        false_suggestion_prefixes=negative_with_hits,
        ranked=quality["ranked"],
        unranked=quality["unranked"],
        mean_reciprocal_rank=sum(reciprocal_ranks) / positives if positives else None,
        success_at=tuple(
            SuccessAt(k=k, successes=sum(passed), prefixes=len(passed))
            for k, passed in sorted(at_cutoff.items())
        ),
    )


def calibration_metrics(report: Report) -> ProbabilityMetrics:
    assignments = 0
    scores: list[float] = []
    labels: list[int] = []
    verified = report.resolver_id is not None and report.provenance_issue is None
    for row in report.rows:
        if row.observed.status is not Status.RESOLVED or row.observed.identity is None:
            continue
        assignments += 1
        score = row.observed.verified_probability
        if verified and score is not None and is_measurable(row.expected, row.issues):
            scores.append(score)
            labels.append(
                int(
                    isinstance(row.expected, Resolved)
                    and row.expected == row.observed.identity
                )
            )
    result = evaluate_calibration(scores, labels) if scores else None
    return ProbabilityMetrics(
        assignments=assignments,
        scores=len(scores),
        brier_score=result.brier_score if result is not None else None,
        expected_calibration_error=result.ece if result is not None else None,
    )
