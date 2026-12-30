"""Labelled case collections and paired evaluation entry points."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Protocol

from resolvekit import Resolver
from resolvekit.evals._execution.capabilities import SharedReplies, ask_capabilities
from resolvekit.evals._execution.custom import (
    EvaluationCase,
    Evaluator,
    apply_evaluators,
)
from resolvekit.evals._execution.resolution import evaluate_case
from resolvekit.evals._inputs.collections import ParseCase, SuggestCase
from resolvekit.evals._inputs.document import DatasetDocument
from resolvekit.evals._inputs.frames import cases_from_dataframe
from resolvekit.evals._inputs.resolution import (
    Case,
    Expectation,
    Resolved,
    _CaseInput,
    validate_pack_id,
)
from resolvekit.evals._results.comparison import Comparison
from resolvekit.evals._results.report import Contract, Label, Report

if TYPE_CHECKING:
    import pandas as pd
    import polars as pl


class _Snapshot(Protocol):
    @property
    def id(self) -> str: ...

    def open(self) -> AbstractContextManager[Resolver]: ...


def _fingerprint(resolver: Resolver) -> tuple[str | None, str | None]:
    try:
        value = Resolver.fingerprint(resolver)
    except Exception as exc:
        return (
            None,
            f"resolver fingerprint could not be verified ({type(exc).__name__}: {exc})",
        )
    if not isinstance(value, str) or not value:
        return None, "resolver fingerprint is unavailable"
    return value, None


@dataclass(frozen=True, slots=True, init=False, repr=False)
class Dataset:
    """An eager, immutable selection of labelled evaluation cases."""

    cases: tuple[EvaluationCase, ...]
    pack_id: str | None
    contract: Contract
    _expectations: tuple[Label, ...]
    evaluators: tuple[Evaluator, ...]

    def __init__(
        self,
        *,
        # mypy infers the base class for a list that holds several kinds of case.
        cases: Iterable[EvaluationCase | _CaseInput],
        pack_id: str | None = None,
        evaluators: Iterable[Evaluator] = (),
    ) -> None:
        if pack_id is not None:
            validate_pack_id(pack_id)
        labelled: list[EvaluationCase] = []
        for case in cases:
            if not isinstance(case, (Case, ParseCase, SuggestCase)):
                raise TypeError(
                    "dataset cases must be Case, ParseCase or SuggestCase instances"
                )
            labelled.append(case)
        checks = tuple(evaluators)
        if any(not isinstance(check, Evaluator) for check in checks):
            raise TypeError("custom evaluators must be Evaluator instances")
        if len({check.name for check in checks}) != len(checks):
            raise ValueError("evaluator names must be unique")
        if len({case.id for case in labelled}) != len(labelled):
            raise ValueError(
                "duplicate case IDs; assign explicit IDs for repeated calls"
            )
        expectations = tuple(
            self._qualify(case.expected, pack_id)
            if isinstance(case, Case)
            else case.expected
            for case in labelled
        )
        contract = Contract.measure(
            (
                (
                    case.id,
                    expected,
                    case._projection,
                    case._tags,
                    case._request_evidence,
                )
                for case, expected in zip(labelled, expectations, strict=True)
            ),
            tuple((check.name, check.version) for check in checks),
        )
        object.__setattr__(self, "cases", tuple(labelled))
        object.__setattr__(self, "pack_id", pack_id)
        object.__setattr__(self, "contract", contract)
        object.__setattr__(self, "_expectations", expectations)
        object.__setattr__(self, "evaluators", checks)

    @staticmethod
    def _qualify(expected: str | Expectation, pack_id: str | None) -> Expectation:
        if isinstance(expected, str):
            if pack_id is None:
                raise ValueError("a string expectation requires a dataset-wide pack_id")
            return Resolved(pack_id=pack_id, entity_id=expected)
        return expected

    @classmethod
    def from_dataframe(
        cls,
        frame: pd.DataFrame | pl.DataFrame,
        *,
        id: str,
        input: str,
        expected: str,
        status: str | None = None,
        pack_id: str | None = None,
        pack_column: str | None = None,
        context: Mapping[str, str] | None = None,
        from_system: str | None = None,
        min_tier: str | None = None,
        prefer_types: str | None = None,
        tags: Sequence[str] = (),
        evaluators: Iterable[Evaluator] = (),
    ) -> Dataset:
        """Freeze scalar cases from named columns of an eager dataframe."""
        cases = cases_from_dataframe(
            frame,
            id=id,
            input=input,
            expected=expected,
            status=status,
            pack_id=pack_id,
            pack_column=pack_column,
            context=context,
            from_system=from_system,
            min_tier=min_tier,
            prefer_types=prefer_types,
            tags=tags,
        )
        return cls(cases=cases, pack_id=pack_id, evaluators=evaluators)

    @classmethod
    def from_json(cls, data: str | bytes) -> Dataset:
        """Load a dataset from the JSON text that the command line reads.

        The document is an object with a list of ``cases``, an optional
        dataset-wide ``pack_id`` and an optional format ``version``, which is 1.
        Each case holds ``input``, ``expected``, ``operation`` (``"resolve"`` by
        default, ``"parse"`` or ``"suggest"``) and the keyword arguments of
        ``Case``, ``ParseCase`` or ``SuggestCase``.
        Evaluators are functions, so the document cannot name them.

        Args:
            data: The JSON text. Read a file with ``Path.read_bytes()``.

        Returns:
            The dataset.

        Raises:
            ValueError: The text is not JSON, has an unknown or invalid field, or
                has a later format version.
        """
        document = DatasetDocument.model_validate_json(data)
        return cls(cases=document.build_cases(), pack_id=document.pack_id)

    def evaluate(self, resolver: Resolver | _Snapshot) -> Report:
        """Borrow a resolver or open and close a retained snapshot.

        Capabilities of your own are asked about the lookup and parse cases without a
        ``timeout`` first, in batches. A case with a ``timeout`` asks on its own,
        and its budget includes that time.
        ``Report.capabilities`` has the calls and the time of each capability for
        these cases. A suggest case asks only ``rerank()``, and is not counted.
        """
        return self._report(resolver, SharedReplies())

    def _report(self, resolver: Resolver | _Snapshot, replies: SharedReplies) -> Report:
        if isinstance(resolver, Resolver):
            return self._evaluate(resolver, replies)
        with resolver.open() as opened:
            report = self._evaluate(opened, replies)
            if report.resolver_id != resolver.id and report.provenance_issue is None:
                return report.model_copy(
                    update={
                        "provenance_issue": "opened resolver fingerprint differs from snapshot ID"
                    }
                )._seal()
            return report

    def _evaluate(self, resolver: Resolver, replies: SharedReplies) -> Report:
        @cache
        def entity_exists(expected: Resolved) -> bool:
            return (
                expected.pack_id in resolver._runner.available_packs
                and resolver._code_lookup.get_entity(
                    expected.pack_id, expected.entity_id
                )
                is not None
            )

        resolver_id, issue = _fingerprint(resolver)
        asked = ask_capabilities(resolver, self.cases, replies)
        rows = tuple(
            apply_evaluators(
                case,
                evaluate_case(resolver, case, expected, entity_exists, asked),
                self.evaluators,
            )
            for case, expected in zip(self.cases, self._expectations, strict=True)
        )
        final_id, final_issue = (
            _fingerprint(resolver) if resolver_id is not None else (None, issue)
        )
        if final_issue is not None:
            issue = final_issue
        elif final_id != resolver_id:
            issue = "resolver fingerprint changed during evaluation"
        return Report(
            contract=self.contract,
            resolver_id=resolver_id,
            provenance_issue=issue,
            rows=rows,
            evaluator_versions=tuple(
                (item.name, item.version) for item in self.evaluators
            ),
            capabilities=asked.uses(),
        )._seal()

    def compare(
        self, *, baseline: Resolver | _Snapshot, candidate: Resolver | _Snapshot
    ) -> Comparison:
        """Evaluate both arms with identical cases and pair results by ID.

        A reply of a capability of your own serves both arms when both resolvers hold
        the same object and the same data, and send it the same batch of questions. A
        batch in which a question failed is sent again, and so are the questions of a
        case with a timeout.
        """
        replies = SharedReplies()
        return Comparison.from_reports(
            baseline=self._report(baseline, replies),
            candidate=self._report(candidate, replies),
        )

    def __repr__(self) -> str:
        return f"Dataset(cases={len(self.cases)})"

    __str__ = __repr__
