"""The JSON form of a dataset."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter, model_validator

from resolvekit._core.util.saved_format import check_format_version
from resolvekit.evals._execution.custom import EvaluationCase
from resolvekit.evals._inputs.collections import ParseCase, Span, SuggestCase
from resolvekit.evals._inputs.resolution import Case, Expectation, Resolved
from resolvekit.evals._results.report import _Evidence

_LOOKUP = TypeAdapter(Annotated[Expectation, Field(discriminator="kind")] | str)
_SPANS = TypeAdapter(tuple[Span, ...])
_RELEVANT = TypeAdapter(tuple[Resolved, ...])


def _case(
    *, input: Any, expected: object, operation: str = "resolve", **options: Any
) -> EvaluationCase:
    """Decode JSON labels. Python constructors own all call options and defaults."""
    match operation:
        case "resolve":
            return Case(input, expected=_LOOKUP.validate_python(expected), **options)
        case "parse":
            return ParseCase(
                input, expected=_SPANS.validate_python(expected), **options
            )
        case "suggest":
            return SuggestCase(
                input, expected=_RELEVANT.validate_python(expected), **options
            )
        case _:
            raise ValueError(f"Unknown evaluation operation {operation!r}")


class DatasetDocument(_Evidence):
    version: Literal[1] = 1
    cases: tuple[dict[str, Any], ...]
    pack_id: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _check_version(cls, value: Any) -> Any:
        if isinstance(value, dict) and "version" in value:
            check_format_version(value["version"], kind="dataset")
        return value

    def build_cases(self) -> Iterator[EvaluationCase]:
        for index, row in enumerate(self.cases):
            try:
                case = _case(**row)
            # A missing or unknown field is a fault in the document.
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid dataset case {index}: {exc}") from exc
            yield case
