"""Directed comparisons that join complete evaluation runs by case ID."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from html import escape
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, Self

from pydantic import TypeAdapter, ValidationError, model_validator
from pydantic.functional_validators import ModelWrapValidatorHandler

from resolvekit._core.util.row_notes import counted
from resolvekit.evals._inputs.resolution import CaseId, request_parts
from resolvekit.evals._inputs.values import Scalar, capture, restore
from resolvekit.evals._results.report import (
    IncompleteEvidenceError,
    QualityError,
    Report,
    Row,
    Status,
    _Evidence,
)

if TYPE_CHECKING:
    import pandas as pd
    import polars as pl


ChangeKind = Literal[
    "regression", "improvement", "changed", "unchanged", "indeterminate"
]


def _signature(row: Row) -> tuple[object, ...]:
    observed = row.observed
    candidates = (
        frozenset(observed.candidates)
        if observed.candidate_order in {"unranked", "interleaved"}
        else observed.candidates
    )
    return (
        observed.status,
        observed.identity,
        candidates,
        observed.projection_evidence,
        observed.spans,
        observed.suggestions,
    )


class Change(_Evidence):
    """The paired observations and outcome for a single case ID."""

    baseline: Row
    candidate: Row
    kind: ChangeKind

    @property
    def case_id(self) -> str | int:
        return self.baseline.case_id

    @property
    def reason(self) -> str:
        return self.candidate.reason

    def __repr__(self) -> str:
        return f"Change(kind={self.kind!r})"

    __str__ = __repr__


class Slice(_Evidence):
    """A fixed cohort of paired cases with explicit denominators."""

    cases: int
    baseline_correct: int
    candidate_correct: int
    regressions: int
    improvements: int
    changed: int
    unchanged: int
    indeterminate: int
    newly_supported: int
    lost_support: int
    common_support: int
    baseline_common_correct: int
    candidate_common_correct: int

    @property
    def baseline_success(self) -> float | None:
        return self.baseline_correct / self.cases if self.cases else None

    @property
    def candidate_success(self) -> float | None:
        return self.candidate_correct / self.cases if self.cases else None

    @property
    def baseline_matched_quality(self) -> float | None:
        return (
            self.baseline_common_correct / self.common_support
            if self.common_support
            else None
        )

    @property
    def candidate_matched_quality(self) -> float | None:
        return (
            self.candidate_common_correct / self.common_support
            if self.common_support
            else None
        )

    @classmethod
    def measure(cls, changes: tuple[Change, ...]) -> Slice:
        before = {
            change.case_id
            for change in changes
            if change.baseline.observed.status is Status.RESOLVED
        }
        after = {
            change.case_id
            for change in changes
            if change.candidate.observed.status is Status.RESOLVED
        }
        common = before & after
        return cls(
            cases=len(changes),
            baseline_correct=sum(change.baseline.passed is True for change in changes),
            candidate_correct=sum(
                change.candidate.passed is True for change in changes
            ),
            regressions=sum(change.kind == "regression" for change in changes),
            improvements=sum(change.kind == "improvement" for change in changes),
            changed=sum(change.kind == "changed" for change in changes),
            unchanged=sum(change.kind == "unchanged" for change in changes),
            indeterminate=sum(change.kind == "indeterminate" for change in changes),
            newly_supported=len(after - before),
            lost_support=len(before - after),
            common_support=len(common),
            baseline_common_correct=sum(
                change.case_id in common
                and change.baseline.expected == change.baseline.observed.identity
                for change in changes
            ),
            candidate_common_correct=sum(
                change.case_id in common
                and change.candidate.expected == change.candidate.observed.identity
                for change in changes
            ),
        )


@dataclass(frozen=True, slots=True)
class SliceGroup:
    """One typed tag value and the paired metrics for its cases."""

    _key: str = field(repr=False)
    metrics: Slice

    @property
    def value(self) -> Scalar:
        return restore(self._key)


class Slices:
    """Look up a scalar or iterate groups without dictionary key collisions."""

    def __init__(self, slices: Mapping[str, Slice]) -> None:
        self._slices = MappingProxyType(dict(slices))

    def __getitem__(self, value: Scalar) -> Slice:
        return self._slices[capture(value)]

    def __iter__(self) -> Iterator[SliceGroup]:
        return (SliceGroup(key, metrics) for key, metrics in self._slices.items())

    def __len__(self) -> int:
        return len(self._slices)

    def __repr__(self) -> str:
        return f"Slices(groups={len(self)})"


def _adds_wrong_answer(before: Row, after: Row) -> bool:
    return (
        before.observed.status is not Status.RESOLVED
        and after.observed.status is Status.RESOLVED
        and after.observed.identity != after.expected
    )


def _classify(before: Row, after: Row) -> ChangeKind:
    if before.passed is None or after.passed is None:
        return "indeterminate"
    if before.passed != after.passed:
        return "regression" if before.passed else "improvement"
    if not before.passed and _adds_wrong_answer(before, after):
        return "regression"
    return "unchanged" if _signature(before) == _signature(after) else "changed"


class Comparison(_Evidence):
    """A detached, directed comparison on an identical evaluation contract."""

    baseline: Report
    candidate: Report

    @model_validator(mode="wrap")
    @classmethod
    def _read_pair(cls, value: Any, handler: ModelWrapValidatorHandler[Self]) -> Self:
        # Older full exports embedded both rows again for every change.
        if isinstance(value, Mapping) and "changes" in value:
            fields = dict(value)
            supplied = TypeAdapter(tuple[Change, ...]).validate_python(
                fields.pop("changes")
            )
            pair = handler(fields)
            if supplied != pair.changes:
                raise IncompleteEvidenceError(
                    "paired changes differ from the recorded report rows"
                )
            return pair
        pair = handler(value)
        pair._aligned_rows()
        return pair

    @classmethod
    def from_reports(cls, *, baseline: Report, candidate: Report) -> Comparison:
        """Pair baseline and candidate rows in baseline order."""
        try:
            return cls(baseline=baseline, candidate=candidate)
        except ValidationError as error:
            # Keep raw evaluation inputs out of the public gate error.
            message = error.errors(include_input=False)[0]["msg"]
            message = message.removeprefix("Value error, ")
            raise IncompleteEvidenceError(message) from None

    def _aligned_rows(self) -> Iterator[tuple[Row, Row]]:
        """Validate both arms eagerly, then join rows in baseline order."""
        baseline, candidate = self.baseline, self.candidate
        previous = {row.case_id for row in baseline.rows}
        proposed = {row.case_id: row for row in candidate.rows}
        if len(previous) != len(baseline.rows) or len(proposed) != len(candidate.rows):
            raise IncompleteEvidenceError(
                "comparison requires unique case IDs in each report"
            )
        if previous != proposed.keys():
            raise IncompleteEvidenceError(
                "comparison requires the same case IDs in both reports"
            )
        if baseline.contract != candidate.contract:
            fields = [
                name
                for name in type(baseline.contract).model_fields
                if getattr(baseline.contract, name) != getattr(candidate.contract, name)
            ]
            if "options" in fields:
                fields[fields.index("options")] = self._other_options(proposed)
            raise IncompleteEvidenceError(
                f"evaluation contract differs: {', '.join(fields)}. The cases of both "
                "reports must be the same and set the same rules"
            )
        return ((row, proposed[row.case_id]) for row in baseline.rows)

    def _other_options(self, proposed: Mapping[CaseId, Row]) -> str:
        """Name the arguments that a case sets to another value in the two reports."""
        found: dict[str, list[CaseId]] = defaultdict(list)
        for row in self.baseline.rows:
            before = request_parts(row.request_evidence)
            after = request_parts(proposed[row.case_id].request_evidence)
            for name in {**before, **after}:
                if before.get(name) != after.get(name):
                    found[name].append(row.case_id)
        return (
            "options ("
            + ", ".join(
                f"{name} in {counted(len(ids), 'case')}, first {ids[0]!r}"
                for name, ids in found.items()
            )
            + ")"
        )

    @property
    def changes(self) -> tuple[Change, ...]:
        """Classify the two reports in baseline order."""
        return tuple(
            Change(baseline=before, candidate=after, kind=_classify(before, after))
            for before, after in self._aligned_rows()
        )

    @property
    def metrics(self) -> Slice:
        return Slice.measure(self.changes)

    @property
    def regressions(self) -> tuple[Change, ...]:
        return tuple(change for change in self.changes if change.kind == "regression")

    @property
    def improvements(self) -> tuple[Change, ...]:
        return tuple(change for change in self.changes if change.kind == "improvement")

    def by(self, tag: str) -> Slices:
        """Measure each value of a configured tag independently."""
        groups: dict[str, list[Change]] = defaultdict(list)
        for change in self.changes:
            tags = change.baseline.tags
            if tag in tags:
                groups[capture(tags[tag])].append(change)
        return Slices(
            {value: Slice.measure(tuple(changes)) for value, changes in groups.items()}
        )

    def assert_no_regressions(self) -> None:
        """Require that no case got worse, with complete evidence for both reports.

        A case gets worse if it passed in the baseline and now fails, or if the
        baseline had no answer and the candidate gives a wrong one.
        """
        blockers = [
            f"{arm} {issue}"
            for arm, report in (
                ("baseline", self.baseline),
                ("candidate", self.candidate),
            )
            for issue in report._blockers()
        ]
        if blockers:
            raise IncompleteEvidenceError("\n".join(blockers))
        # model_copy(update=...) bypasses validation, even for derived properties.
        if "changes" in self.model_fields_set:
            raise IncompleteEvidenceError(
                "paired changes differ from the recorded report rows"
            )
        if not any(row.passed for row in self.baseline.rows):
            raise IncompleteEvidenceError(
                "comparison requires at least one baseline success"
            )
        if regressions := self.regressions:
            raise QualityError(
                "\n".join(
                    f"{change.case_id!r}: {change.reason}" for change in regressions
                )
            )

    def _records(self) -> list[dict[str, object]]:
        return [
            {
                "case_id": change.case_id,
                "input": change.baseline.input,
                "baseline_status": change.baseline.observed.status.value,
                "candidate_status": change.candidate.observed.status.value,
                "baseline_passed": change.baseline.passed,
                "candidate_passed": change.candidate.passed,
                "change": change.kind,
                "reason": change.reason,
                **change.baseline._frame_labels(),
                **change.baseline.observed._frame_evidence(
                    change.baseline.expected.kind, "baseline_"
                ),
                **change.candidate.observed._frame_evidence(
                    change.candidate.expected.kind, "candidate_"
                ),
            }
            for change in self.changes
        ]

    def to_pandas(self) -> pd.DataFrame:
        """Export paired decisions with original inputs and identifiers."""
        from resolvekit.evals._inputs.frames import to_pandas

        return to_pandas(self._records())

    def to_polars(self) -> pl.DataFrame:
        """Export paired decisions with original inputs and identifiers."""
        from resolvekit.evals._inputs.frames import to_polars

        return to_polars(self._records())

    def summary(self) -> dict[str, object]:
        return {
            **self.metrics.model_dump(),
            "baseline": self.baseline.summary(),
            "candidate": self.candidate.summary(),
        }

    def to_json(self, *, full: bool = False) -> str:
        """Serialize a redacted summary or explicitly export full local evidence."""
        return (
            self.model_dump_json(indent=2)
            if full
            else json.dumps(self.summary(), indent=2)
        )

    def __repr__(self) -> str:
        metrics = self.metrics
        text = f"Comparison(cases={metrics.cases}, regressions={metrics.regressions}, improvements={metrics.improvements})"
        for arm in ("baseline", "candidate"):
            report = getattr(self, arm)
            rows = report.rows
            if rows and all(row.observed.status is Status.ERROR for row in rows):
                text += f"\nEvery {arm} case failed. The first: {rows[0].reason}"
            elif issues := report._absent_lines():
                text += f"\nThe gates refuse the {arm}:"
                text += "".join(f"\n  {issue}" for issue in issues)
        return text

    __str__ = __repr__

    def _repr_html_(self) -> str:
        return f"<pre>{escape(repr(self))}</pre>"
