"""Detached evidence and strict quality assertions."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import MISSING, asdict, fields, is_dataclass
from enum import StrEnum
from html import escape
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)
from pydantic.functional_validators import ModelWrapValidatorHandler
from pydantic_core import to_jsonable_python

from resolvekit._core.errors_base import ResolverError
from resolvekit._core.util.saved_format import check_format_version
from resolvekit.evals._inputs.collections import ParseExpectation, SuggestExpectation
from resolvekit.evals._inputs.resolution import CaseId, Expectation, Resolved
from resolvekit.evals._inputs.values import Scalar, identity, restore

if TYPE_CHECKING:
    import pandas as pd
    import polars as pl

    from resolvekit.evals._results.metrics import (
        ParseMetrics,
        ProbabilityMetrics,
        SuggestMetrics,
    )


class EvaluationError(ResolverError, ValueError):
    """The evidence or outcomes failed an evaluation assertion."""

    code = "evaluation_error"


class IncompleteEvidenceError(EvaluationError):
    """Required observations or verified evidence are unavailable."""

    code = "incomplete_evidence"


class QualityError(EvaluationError):
    """A complete evaluation exhibited a quality failure."""

    code = "quality_failure"


# The most issues that a printed report lists.
_SHOWN_ISSUES = 5


class Status(StrEnum):
    RESOLVED = "resolved"
    AMBIGUOUS = "ambiguous"
    NO_MATCH = "no_match"
    INVALID_INPUT = "invalid_input"
    BLOCKED = "blocked"
    ERROR = "error"
    PARSED = "parsed"
    SUGGESTED = "suggested"


class _Evidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _fields_in_use(label: object) -> object:
    """Leave out default values, so that a field added later keeps the digest."""
    if isinstance(label, tuple):
        return tuple(map(_fields_in_use, label))
    if not is_dataclass(label):
        return label
    used = {}
    for field in fields(label):
        value = getattr(label, field.name)
        default = (
            field.default
            if field.default_factory is MISSING
            else field.default_factory()
        )
        if value != default or field.name == "kind":
            used[field.name] = _fields_in_use(value)
    return used


class Contract(_Evidence):
    """Independent fingerprints of the selected cohort and evaluation inputs."""

    cohort: str
    labels: str
    tags: str
    options: str
    rules: str

    @classmethod
    def measure(
        cls,
        entries: Iterable[tuple[CaseId, Label, str | None, str, str]],
        evaluators: tuple[tuple[str, str], ...],
    ) -> Contract:
        rows = sorted(entries, key=lambda row: (isinstance(row[0], str), row[0]))
        return cls(
            cohort=identity(tuple(case_id for case_id, *_ in rows)),
            labels=identity(
                tuple(
                    (case_id, _fields_in_use(label), projection)
                    for case_id, label, projection, _, _ in rows
                )
            ),
            tags=identity(tuple((case_id, tags) for case_id, _, _, tags, _ in rows)),
            options=identity(
                tuple((case_id, restore(request)) for case_id, _, _, _, request in rows)
            ),
            rules=identity(("resolvekit.evals", 2, evaluators)),
        )


class SpanObservation(_Evidence):
    start: int
    end: int
    status: Status
    identity: Resolved | None = None


class SuggestionObservation(_Evidence):
    identity: Resolved
    ranking_quality: Literal["ranked", "unranked"]
    match_class: str


class CheckResult(_Evidence):
    """A custom evaluator's required check and optional local detail."""

    passed: bool
    detail: str | None = None


class EvaluatorObservation(_Evidence):
    name: str
    version: str
    result: CheckResult | None = None
    error_detail: str | None = None


def combine_verdict(
    passed: bool | None, observations: Iterable[EvaluatorObservation]
) -> bool | None:
    """Combine the label and required checks, giving incomplete evidence precedence."""
    for observation in observations:
        if observation.result is None or observation.error_detail is not None:
            return None
        if passed is True:
            passed = observation.result.passed
    return passed


Label = Expectation | ParseExpectation | SuggestExpectation


class Observation(_Evidence):
    """A frozen decision made by one execution of the resolver.

    ``capabilities`` names your own capabilities that gave an answer for the row, or that
    failed on it.
    """

    status: Status
    identity: Resolved | None = None
    candidates: tuple[Resolved, ...] = ()
    candidate_order: Literal["ranked", "unranked", "interleaved"] | None = None
    candidates_complete: bool = True
    score: float | None = None
    verified_probability: float | None = Field(default=None, ge=0, le=1)
    spans: tuple[SpanObservation, ...] = ()
    suggestions: tuple[SuggestionObservation, ...] = ()
    reasons: tuple[str, ...] = ()
    effective_context_evidence: str | None = None
    projection_evidence: str | None = None
    projection_issue: str | None = None
    pack_failures: tuple[tuple[str, tuple[str, ...]], ...] = ()
    error_detail: str | None = None
    capabilities: tuple[str, ...] = ()

    @property
    def effective_context(self) -> dict[str, object] | None:
        return (
            restore(self.effective_context_evidence)
            if self.effective_context_evidence is not None
            else None
        )

    @property
    def projection(self) -> object:
        return (
            restore(self.projection_evidence)
            if self.projection_evidence is not None
            else None
        )

    def _frame_evidence(self, operation: str, prefix: str = "") -> dict[str, object]:
        return {
            f"{prefix}effective_context": self.effective_context,
            f"{prefix}capabilities": list(self.capabilities) or None,
            f"{prefix}spans": [span.model_dump(mode="json") for span in self.spans]
            if operation == "parse"
            else None,
            f"{prefix}suggestions": [
                hit.model_dump(mode="json") for hit in self.suggestions
            ]
            if operation == "suggest"
            else None,
        }

    def __repr__(self) -> str:
        return f"Observation(status={self.status.value!r})"

    __str__ = __repr__


class Row(_Evidence):
    """Expected and observed states for one case."""

    case_id: CaseId
    expected: Annotated[Label, Field(discriminator="kind")]
    observed: Observation
    passed: bool | None
    reason: str
    issues: tuple[str, ...] = ()
    evaluators: tuple[EvaluatorObservation, ...] = ()
    input_evidence: str
    request_evidence: str
    supplied_context_evidence: str
    tags_evidence: str
    expected_projection_evidence: str | None = None

    @property
    def input(self) -> object:
        return restore(self.input_evidence)

    @property
    def tags(self) -> dict[str, Scalar]:
        return restore(self.tags_evidence)

    @property
    def supplied_context(self) -> dict[str, object] | None:
        return restore(self.supplied_context_evidence)

    def _frame_labels(self) -> dict[str, object]:
        expected = self.expected
        return {
            "supplied_context": self.supplied_context,
            "expected_spans": [
                {
                    "start": span.start,
                    "end": span.end,
                    "identity": asdict(span.identity) if span.identity else None,
                }
                for span in expected.spans
            ]
            if isinstance(expected, ParseExpectation)
            else None,
            "expected_suggestions": [asdict(hit) for hit in expected.relevant]
            if isinstance(expected, SuggestExpectation)
            else None,
            "required_rank": expected.k
            if isinstance(expected, SuggestExpectation)
            else None,
        }

    def __repr__(self) -> str:
        return f"Row(passed={self.passed!r}, status={self.observed.status.value!r})"

    __str__ = __repr__


class Metrics(_Evidence):
    """Counts and fixed-corpus rates with their denominators."""

    cases: int
    correct: int
    incorrect: int
    indeterminate: int
    errors: int
    matched: int
    matched_correct: int
    false_assignments: int
    false_abstentions: int
    ambiguous: int

    @property
    def success(self) -> float | None:
        return self.correct / self.cases if self.cases else None

    @property
    def matched_quality(self) -> float | None:
        return self.matched_correct / self.matched if self.matched else None

    @classmethod
    def measure(cls, rows: tuple[Row, ...]) -> Metrics:
        matched = tuple(row for row in rows if row.observed.status is Status.RESOLVED)
        matched_correct = sum(row.expected == row.observed.identity for row in matched)
        return cls(
            cases=len(rows),
            correct=sum(row.passed is True for row in rows),
            incorrect=sum(row.passed is False for row in rows),
            indeterminate=sum(row.passed is None for row in rows),
            errors=sum(
                row.observed.status is Status.ERROR
                or bool(row.observed.pack_failures)
                or row.observed.projection_issue is not None
                or any(item.error_detail is not None for item in row.evaluators)
                for row in rows
            ),
            matched=len(matched),
            matched_correct=matched_correct,
            false_assignments=len(matched) - matched_correct,
            false_abstentions=sum(
                isinstance(row.expected, Resolved)
                and row.observed.status is Status.NO_MATCH
                for row in rows
            ),
            ambiguous=sum(row.observed.status is Status.AMBIGUOUS for row in rows),
        )


class CapabilityUse(_Evidence):
    """The work of one capability of your own during an evaluation.

    Attributes:
        name: The capability.
        calls: How often its methods were called.
        texts: How many questions those calls sent. The same text with another context
            is another question.
        reused: How many questions had an answer from the other arm of a comparison.
        seconds: The time spent in the methods. No row's ``timeout`` covers it.
    """

    name: str
    calls: int
    texts: int
    reused: int
    seconds: float


class Report(_Evidence):
    """Detached results for one resolver and one evaluation contract."""

    version: Literal[1] = 1
    contract: Contract
    resolver_id: str | None
    provenance_issue: str | None = None
    rows: tuple[Row, ...]
    evaluator_versions: tuple[tuple[str, str], ...] = ()
    evidence_id: str | None = None
    capabilities: tuple[CapabilityUse, ...] = ()

    @model_validator(mode="wrap")
    @classmethod
    def _read(cls, value: Any, handler: ModelWrapValidatorHandler[Self]) -> Self:
        if not isinstance(value, Mapping):
            return handler(value)
        if "version" in value:
            check_format_version(value["version"], kind="report")
        report = handler(value)
        if report.evidence_id is None or report.evidence_id == report._evidence_id():
            return report
        # The ID covers the fields that existed when the report was saved.
        saved = {name: item for name, item in value.items() if name != "evidence_id"}
        if report.evidence_id == identity(to_jsonable_python(saved)):
            # Report(**saved) keeps this instance and would drop a copy.
            object.__setattr__(report, "evidence_id", report._evidence_id())
        return report

    @property
    def metrics(self) -> Metrics:
        return Metrics.measure(self.rows)

    def _evidence_id(self) -> str:
        return identity(self.model_dump(mode="json", exclude={"evidence_id"}))

    def _seal(self) -> Self:
        return self.model_copy(update={"evidence_id": self._evidence_id()})

    def _blockers(self) -> list[str]:
        blockers = []
        if self.evidence_id != self._evidence_id():
            blockers.append("full report evidence is missing or has changed")
        if self.resolver_id is None or self.provenance_issue is not None:
            blockers.append(
                self.provenance_issue or "resolver provenance is unavailable"
            )
        if not self.rows:
            blockers.append("at least one expectation is required")
        for row in self.rows:
            blockers.extend(f"{row.case_id!r}: {issue}" for issue in row.issues)
            if row.passed is None and not row.issues:
                blockers.append(f"{row.case_id!r}: {row.reason}")
        return blockers

    def assert_passed(self) -> None:
        """Require complete evidence and successful checks on every row."""
        if blockers := self._blockers():
            raise IncompleteEvidenceError("\n".join(blockers))
        self._assert_quality()

    def _assert_quality(self) -> None:
        """Check outcomes after the report or comparison has verified evidence."""
        if failures := [
            f"{row.case_id!r}: {row.reason}" for row in self.rows if row.passed is False
        ]:
            raise QualityError("\n".join(failures))

    @property
    def parse_metrics(self) -> ParseMetrics:
        from resolvekit.evals._results.metrics import parse_metrics

        return parse_metrics(self)

    @property
    def suggestion_metrics(self) -> SuggestMetrics:
        from resolvekit.evals._results.metrics import suggestion_metrics

        return suggestion_metrics(self)

    @property
    def calibration(self) -> ProbabilityMetrics:
        from resolvekit.evals._results.metrics import calibration_metrics

        return calibration_metrics(self)

    def summary(self) -> dict[str, object]:
        """Return aggregate metrics suitable for sharing."""
        metrics = self.metrics
        capabilities = [
            use.model_dump()
            | {"rows": sum(use.name in row.observed.capabilities for row in self.rows)}
            for use in self.capabilities
        ]
        return {
            **metrics.model_dump(),
            "success": metrics.success,
            "matched_quality": metrics.matched_quality,
            "parse": self.parse_metrics.summary(),
            "suggestion": self.suggestion_metrics.summary(),
            "calibration": self.calibration.summary(),
            **({"capabilities": capabilities} if capabilities else {}),
        }

    def to_json(self, *, full: bool = False) -> str:
        """Serialize a redacted summary or explicitly export full local evidence."""
        return (
            self.model_dump_json(indent=2)
            if full
            else json.dumps(self.summary(), indent=2)
        )

    def _records(self) -> list[dict[str, object]]:
        return [
            {
                "case_id": row.case_id,
                "input": row.input,
                "expected_status": row.expected.kind,
                "expected_pack_id": row.expected.pack_id
                if isinstance(row.expected, Resolved)
                else None,
                "expected_entity_id": row.expected.entity_id
                if isinstance(row.expected, Resolved)
                else None,
                "status": row.observed.status.value,
                "pack_id": row.observed.identity.pack_id
                if row.observed.identity
                else None,
                "entity_id": row.observed.identity.entity_id
                if row.observed.identity
                else None,
                "score": row.observed.score,
                "passed": row.passed,
                "reason": row.reason,
                **row._frame_labels(),
                **row.observed._frame_evidence(row.expected.kind),
            }
            for row in self.rows
        ]

    def to_pandas(self) -> pd.DataFrame:
        """Export row decisions, including original inputs and identifiers."""
        from resolvekit.evals._inputs.frames import to_pandas

        return to_pandas(self._records())

    def to_polars(self) -> pl.DataFrame:
        """Export row decisions, including original inputs and identifiers."""
        from resolvekit.evals._inputs.frames import to_polars

        return to_polars(self._records())

    def _issue_lines(self) -> list[str]:
        """Return the first issues that the counts do not show.

        A case without a verdict counts as an error or as indeterminate, and its issue
        can hold the text of an exception.
        """
        issues = [
            f"{row.case_id!r}: {issue}"
            for row in self.rows
            if row.passed is not None
            for issue in row.issues
        ]
        if (left := len(issues) - _SHOWN_ISSUES) > 0:
            return [*issues[:_SHOWN_ISSUES], f"and {left} more"]
        return issues

    def __repr__(self) -> str:
        metrics = self.metrics
        text = f"Report(correct={metrics.correct}/{metrics.cases}, errors={metrics.errors}, indeterminate={metrics.indeterminate})"
        if issues := self._issue_lines():
            text += "\nThe gates refuse this report:"
            text += "".join(f"\n  {issue}" for issue in issues)
        return text

    __str__ = __repr__

    def _repr_html_(self) -> str:
        return f"<pre>{escape(repr(self))}</pre>"
