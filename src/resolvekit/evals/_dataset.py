"""Labelled case collections and paired evaluation entry points."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Protocol

from resolvekit import Resolver
from resolvekit.evals._cases import Case, Expectation, Resolved, validate_pack_id
from resolvekit.evals._comparison import Comparison
from resolvekit.evals._decision import evaluate_case
from resolvekit.evals._frames import cases_from_dataframe
from resolvekit.evals._report import Contract, Report
from resolvekit.evals._values import capture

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
            f"resolver fingerprint could not be verified ({type(exc).__name__})",
        )
    if not isinstance(value, str) or not value:
        return None, "resolver fingerprint is unavailable"
    return value, None


@dataclass(frozen=True, slots=True, init=False, repr=False)
class Dataset:
    """An eager, immutable selection of labelled evaluation cases."""

    cases: tuple[Case, ...]
    pack_id: str | None
    contract: Contract
    _expectations: tuple[Expectation, ...]

    def __init__(self, *, cases: Iterable[Case], pack_id: str | None = None) -> None:
        if pack_id is not None:
            validate_pack_id(pack_id)
        labelled = tuple(cases)
        if any(not isinstance(case, Case) for case in labelled):
            raise TypeError("dataset cases must be Case instances")
        if len({case.id for case in labelled}) != len(labelled):
            raise ValueError(
                "duplicate case IDs; assign explicit IDs for repeated calls"
            )
        expectations = tuple(self._qualify(case.expected, pack_id) for case in labelled)
        contract = Contract.measure(
            (case.id, expected, case._projection, case._tags, capture(case._request()))
            for case, expected in zip(labelled, expectations, strict=True)
        )
        object.__setattr__(self, "cases", labelled)
        object.__setattr__(self, "pack_id", pack_id)
        object.__setattr__(self, "contract", contract)
        object.__setattr__(self, "_expectations", expectations)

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
        tags: Sequence[str] = (),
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
            tags=tags,
        )
        return cls(cases=cases, pack_id=pack_id)

    def evaluate(self, resolver: Resolver | _Snapshot) -> Report:
        """Borrow a resolver or open and close a retained snapshot."""
        if isinstance(resolver, Resolver):
            return self._evaluate(resolver)
        with resolver.open() as opened:
            report = self._evaluate(opened)
            if report.resolver_id != resolver.id and report.provenance_issue is None:
                return report.model_copy(
                    update={
                        "provenance_issue": "opened resolver fingerprint differs from snapshot ID"
                    }
                )._seal()
            return report

    def _evaluate(self, resolver: Resolver) -> Report:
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
        rows = tuple(
            evaluate_case(resolver, case, expected, entity_exists)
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
        )._seal()

    def compare(
        self, *, baseline: Resolver | _Snapshot, candidate: Resolver | _Snapshot
    ) -> Comparison:
        """Evaluate both arms with identical cases and pair results by ID."""
        return Comparison.from_reports(
            baseline=self.evaluate(baseline), candidate=self.evaluate(candidate)
        )

    def __repr__(self) -> str:
        return f"Dataset(cases={len(self.cases)})"

    __str__ = __repr__
