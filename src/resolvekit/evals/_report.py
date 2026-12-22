"""Detached evidence and strict quality assertions."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import asdict
from enum import StrEnum
from html import escape
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from resolvekit.evals._cases import CaseId, Expectation, Resolved
from resolvekit.evals._values import Scalar, identity, restore

if TYPE_CHECKING:
    import pandas as pd
    import polars as pl


class EvaluationError(ValueError):
    """The evidence or outcomes failed an evaluation assertion."""


class IncompleteEvidenceError(EvaluationError):
    """Required observations or verified evidence are unavailable."""


class QualityError(EvaluationError):
    """A complete evaluation exhibited a quality failure."""


class Status(StrEnum):
    RESOLVED = "resolved"
    AMBIGUOUS = "ambiguous"
    NO_MATCH = "no_match"
    INVALID_INPUT = "invalid_input"
    BLOCKED = "blocked"
    ERROR = "error"


class _Evidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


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
        entries: Iterable[tuple[CaseId, Expectation, str | None, str, str]],
    ) -> Contract:
        rows = sorted(entries, key=lambda row: (isinstance(row[0], str), row[0]))
        return cls(
            cohort=identity(tuple(case_id for case_id, *_ in rows)),
            labels=identity(
                tuple(
                    (case_id, asdict(label), projection)
                    for case_id, label, projection, _, _ in rows
                )
            ),
            tags=identity(tuple((case_id, tags) for case_id, _, _, tags, _ in rows)),
            options=identity(
                tuple((case_id, restore(request)) for case_id, _, _, _, request in rows)
            ),
            rules=identity(("resolvekit.evals", 2, ())),
        )


class Observation(_Evidence):
    """A frozen decision made by one execution of the resolver."""

    status: Status
    identity: Resolved | None = None
    candidates: tuple[Resolved, ...] = ()
    candidate_order: Literal["ranked", "unranked", "interleaved"] | None = None
    candidates_complete: bool = True
    confidence: float | None = None
    reasons: tuple[str, ...] = ()
    effective_context_evidence: str | None = None
    projection_evidence: str | None = None
    projection_issue: str | None = None
    pack_failures: tuple[tuple[str, tuple[str, ...]], ...] = ()
    error_detail: str | None = None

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

    def __repr__(self) -> str:
        return f"Observation(status={self.status.value!r})"

    __str__ = __repr__


class Row(_Evidence):
    """Expected and observed states for one case."""

    case_id: CaseId
    expected: Annotated[Expectation, Field(discriminator="kind")]
    observed: Observation
    passed: bool | None
    reason: str
    issues: tuple[str, ...] = ()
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
        return cls(
            cases=len(rows),
            correct=sum(row.passed is True for row in rows),
            incorrect=sum(row.passed is False for row in rows),
            indeterminate=sum(row.passed is None for row in rows),
            errors=sum(
                row.observed.status is Status.ERROR
                or bool(row.observed.pack_failures)
                or row.observed.projection_issue is not None
                for row in rows
            ),
            matched=len(matched),
            matched_correct=sum(row.passed is True for row in matched),
            false_assignments=sum(
                row.expected != row.observed.identity for row in matched
            ),
            false_abstentions=sum(
                isinstance(row.expected, Resolved)
                and row.observed.status is Status.NO_MATCH
                for row in rows
            ),
            ambiguous=sum(row.observed.status is Status.AMBIGUOUS for row in rows),
        )


class Report(_Evidence):
    """Detached results for one resolver and one evaluation contract."""

    contract: Contract
    resolver_id: str | None
    provenance_issue: str | None = None
    rows: tuple[Row, ...]
    evidence_id: str | None = None

    @property
    def metrics(self) -> Metrics:
        return Metrics.measure(self.rows)

    def _evidence_id(self) -> str:
        return identity(self.model_dump(mode="json", exclude={"evidence_id"}))

    def _seal(self) -> Report:
        return self.model_copy(update={"evidence_id": self._evidence_id()})

    def _blockers(self) -> list[str]:
        from resolvekit.evals._decision import grade_observation

        blockers = []
        if self.evidence_id != self._evidence_id():
            blockers.append("full report evidence is missing or has changed")
        if self.resolver_id is None or self.provenance_issue is not None:
            blockers.append(
                self.provenance_issue or "resolver provenance is unavailable"
            )
        if not self.rows:
            blockers.append("at least one expectation is required")
        elif len({row.case_id for row in self.rows}) != len(self.rows):
            blockers.append("case IDs are duplicated")
        else:
            rebuilt = Contract.measure(
                (
                    row.case_id,
                    row.expected,
                    row.expected_projection_evidence,
                    row.tags_evidence,
                    row.request_evidence,
                )
                for row in self.rows
            )
            if rebuilt != self.contract:
                blockers.append(
                    "case evidence differs from the reported evaluation contract"
                )
        for row in self.rows:
            agrees, _ = grade_observation(
                row.expected, row.observed, row.expected_projection_evidence
            )
            if agrees != row.passed:
                blockers.append(
                    f"{row.case_id!r}: verdict differs from the recorded observations"
                )
            if row.observed.pack_failures and not row.issues:
                blockers.append(
                    f"{row.case_id!r}: a pack failed during the observed operation"
                )
            if row.observed.projection_issue is not None and not row.issues:
                blockers.append(
                    f"{row.case_id!r}: required projection evidence is missing"
                )
            blockers.extend(f"{row.case_id!r}: {issue}" for issue in row.issues)
            if row.passed is None and not row.issues:
                blockers.append(f"{row.case_id!r}: {row.reason}")
        return blockers

    def assert_passed(self) -> None:
        """Require complete evidence and successful checks on every row."""
        if blockers := self._blockers():
            raise IncompleteEvidenceError("\n".join(blockers))
        if failures := [
            f"{row.case_id!r}: {row.reason}" for row in self.rows if row.passed is False
        ]:
            raise QualityError("\n".join(failures))

    def summary(self) -> dict[str, int | float | None]:
        """Return aggregate metrics suitable for sharing."""
        metrics = self.metrics
        return {
            **metrics.model_dump(),
            "success": metrics.success,
            "matched_quality": metrics.matched_quality,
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
                "confidence": row.observed.confidence,
                "passed": row.passed,
                "reason": row.reason,
            }
            for row in self.rows
        ]

    def to_pandas(self) -> pd.DataFrame:
        """Export row decisions, including original inputs and identifiers."""
        from resolvekit.evals._frames import to_pandas

        return to_pandas(self._records())

    def to_polars(self) -> pl.DataFrame:
        """Export row decisions, including original inputs and identifiers."""
        from resolvekit.evals._frames import to_polars

        return to_polars(self._records())

    def __repr__(self) -> str:
        metrics = self.metrics
        return f"Report(correct={metrics.correct}/{metrics.cases}, errors={metrics.errors}, indeterminate={metrics.indeterminate})"

    __str__ = __repr__

    def _repr_html_(self) -> str:
        return f"<pre>{escape(repr(self))}</pre>"
