"""Case and label types for parsing and suggestions."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import ConfigDict, StrictInt, with_config

from resolvekit.core.model import ResolutionContext
from resolvekit.core.util.arguments import refuse_argument
from resolvekit.evals._inputs.resolution import CaseId, Resolved, _CaseInput
from resolvekit.evals._inputs.values import Scalar


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True, slots=True, kw_only=True)
class Span:
    """A gold mention at original Unicode code-point offsets.

    An omitted identity explicitly requires an emitted no-match (NIL) span.
    """

    start: StrictInt
    end: StrictInt
    identity: Resolved | None = None

    def __post_init__(self) -> None:
        if self.identity is not None and not isinstance(self.identity, Resolved):
            raise TypeError("span identity must be a qualified Resolved value")
        if (
            type(self.start) is not int
            or type(self.end) is not int
            or not 0 <= self.start < self.end
        ):
            raise ValueError("span offsets must satisfy 0 <= start < end")


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True, slots=True)
class ParseExpectation:
    spans: tuple[Span, ...]
    nil: Literal["require", "ignore"] = "require"
    kind: Literal["parse"] = "parse"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True, slots=True)
class SuggestExpectation:
    relevant: tuple[Resolved, ...]
    k: StrictInt
    kind: Literal["suggest"] = "suggest"


@dataclass(frozen=True, slots=True, init=False, repr=False)
class ParseCase(_CaseInput):
    """Evaluate detection and linking on a single text."""

    expected: ParseExpectation
    confidence_threshold: float | None
    _projection = None

    def __init__(
        self,
        text: str,
        *,
        expected: Iterable[Span],
        id: CaseId | None = None,
        domain: str | Sequence[str] | None = None,
        context: ResolutionContext | Mapping[str, object] | None = None,
        timeout: float | None = None,
        confidence_threshold: float | None = None,
        nil: Literal["require", "ignore"] = "require",
        tags: Mapping[str, Scalar] | None = None,
    ) -> None:
        if not isinstance(text, str):
            raise TypeError("parse input must be text")
        if nil not in {"require", "ignore"}:
            raise ValueError("nil must be 'require' or 'ignore'")
        spans = tuple(expected)
        if any(not isinstance(span, Span) or span.end > len(text) for span in spans):
            raise ValueError("expected spans must fit within the original text")
        if nil == "ignore" and any(span.identity is None for span in spans):
            raise ValueError("explicit NIL labels require nil='require'")
        if confidence_threshold is not None and (
            isinstance(confidence_threshold, bool)
            or not isinstance(confidence_threshold, (float, int))
            or not math.isfinite(confidence_threshold)
            or not 0 <= confidence_threshold <= 1
        ):
            raise ValueError("parse confidence_threshold must be between zero and one")
        self._init_input(
            input=text, domain=domain, context=context, timeout=timeout, tags=tags
        )
        object.__setattr__(self, "expected", ParseExpectation(spans, nil))
        object.__setattr__(self, "confidence_threshold", confidence_threshold)
        self._init_request(id, "parse", confidence_threshold)

    def __repr__(self) -> str:
        return "ParseCase(operation='parse')"


@dataclass(frozen=True, slots=True, init=False, repr=False)
class SuggestCase(_CaseInput):
    """Evaluate ranked suggestions against a qualified relevance set."""

    expected: SuggestExpectation
    top_k: int
    fuzzy: Literal["auto", "always", "never"]
    entity_type: str | tuple[str, ...] | None
    _projection = None

    @refuse_argument("context", "narrow the suggestions with domain= or entity_type=")
    def __init__(
        self,
        prefix: str,
        *,
        expected: Iterable[Resolved],
        id: CaseId | None = None,
        k: int = 5,
        top_k: int = 10,
        domain: str | Sequence[str] | None = None,
        entity_type: str | Sequence[str] | None = None,
        fuzzy: Literal["auto", "always", "never"] = "auto",
        timeout: float | None = None,
        tags: Mapping[str, Scalar] | None = None,
    ) -> None:
        if not isinstance(prefix, str):
            raise TypeError("suggestion input must be a string")
        if type(k) is not int or type(top_k) is not int or not 1 <= k <= top_k <= 100:
            raise ValueError("suggestion cutoffs must satisfy 1 <= k <= top_k <= 100")
        if fuzzy not in {"auto", "always", "never"}:
            raise ValueError("fuzzy must be 'auto', 'always' or 'never'")
        relevant = tuple(expected)
        if any(not isinstance(item, Resolved) for item in relevant) or len(
            set(relevant)
        ) != len(relevant):
            raise ValueError(
                "suggestion labels must contain unique qualified identities"
            )
        if entity_type is not None and (
            not isinstance(entity_type, Sequence)
            or not all(isinstance(item, str) for item in entity_type)
        ):
            raise ValueError("entity_type must be a name or sequence of names")
        types = (
            entity_type
            if isinstance(entity_type, str) or entity_type is None
            else tuple(entity_type)
        )
        self._init_input(
            input=prefix, domain=domain, context=None, timeout=timeout, tags=tags
        )
        object.__setattr__(self, "expected", SuggestExpectation(relevant, k))
        object.__setattr__(self, "entity_type", types)
        object.__setattr__(self, "fuzzy", fuzzy)
        object.__setattr__(self, "top_k", top_k)
        self._init_request(id, "suggest", types, fuzzy, top_k)

    def __repr__(self) -> str:
        return "SuggestCase(operation='suggest')"
