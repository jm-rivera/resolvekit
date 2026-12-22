"""Cases and expected decisions for scalar resolution."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from resolvekit.core.model import ResolutionContext
from resolvekit.core.model.entity_attributes import validate_pivot_target
from resolvekit.evals._values import Scalar, capture, identity, restore

CaseId = str | int


def validate_case_id(case_id: object) -> None:
    if type(case_id) is int or (isinstance(case_id, str) and case_id.strip()):
        return
    raise ValueError("case ID must be a non-empty string or an integer")


def validate_pack_id(pack_id: object) -> None:
    if (
        not isinstance(pack_id, str)
        or not pack_id
        or any(char.isspace() or char == "/" for char in pack_id)
    ):
        raise ValueError("pack_id must be a non-empty pack identifier")


def validate_entity_id(entity_id: object) -> None:
    if not isinstance(entity_id, str) or not entity_id.strip():
        raise ValueError("expected a nonblank canonical entity ID")


@dataclass(frozen=True, slots=True, kw_only=True)
class Resolved:
    """A canonical entity qualified by its resolver pack."""

    pack_id: str
    entity_id: str
    kind: Literal["resolved"] = "resolved"

    def __post_init__(self) -> None:
        validate_pack_id(self.pack_id)
        validate_entity_id(self.entity_id)


@dataclass(frozen=True, slots=True, init=False)
class Ambiguous:
    """An ambiguous decision with optional required qualified candidates."""

    includes: tuple[Resolved, ...]
    kind: Literal["ambiguous"] = "ambiguous"

    def __init__(self, includes: Iterable[Resolved] = ()) -> None:
        identities = tuple(includes)
        if any(not isinstance(item, Resolved) for item in identities):
            raise TypeError("Ambiguous.includes must contain Resolved identities")
        if len(set(identities)) != len(identities):
            raise ValueError("Ambiguous.includes contains duplicate identities")
        object.__setattr__(self, "includes", identities)
        object.__setattr__(self, "kind", "ambiguous")


@dataclass(frozen=True, slots=True)
class NoMatch:
    """An ordinary abstention from a valid unblocked query."""

    kind: Literal["no_match"] = "no_match"


@dataclass(frozen=True, slots=True)
class InvalidInput:
    """A missing or invalid scalar query."""

    kind: Literal["invalid_input"] = "invalid_input"


@dataclass(frozen=True, slots=True)
class Blocked:
    """An input intercepted by the resolver sentinel blocklist."""

    kind: Literal["blocked"] = "blocked"


Expectation = Resolved | Ambiguous | NoMatch | InvalidInput | Blocked


class _Omitted:
    pass


OMITTED = _Omitted()


@dataclass(frozen=True, slots=True, init=False, repr=False)
class Case:
    """An individual lookup with optional projection and independent slice tags."""

    id: CaseId
    expected: Expectation | str
    domain: str | tuple[str, ...] | None
    from_system: str | None
    timeout: float | None
    to: str | None
    _input: str
    _context: str
    _typed_context: bool
    _tags: str
    _projection: str | None

    def __init__(
        self,
        input: object,
        *,
        expected: Expectation | str,
        id: CaseId | None = None,
        domain: str | Sequence[str] | None = None,
        context: ResolutionContext | Mapping[str, object] | None = None,
        from_system: str | None = None,
        timeout: float | None = None,
        to: str | None = None,
        expected_projection: object = OMITTED,
        tags: Mapping[str, Scalar] | None = None,
    ) -> None:
        if isinstance(expected, str):
            validate_entity_id(expected)
        elif not isinstance(
            expected, (Resolved, Ambiguous, NoMatch, InvalidInput, Blocked)
        ):
            raise ValueError("case requires an explicit expected decision")
        if to is not None:
            validate_pivot_target(to)
        if timeout is not None and (not math.isfinite(timeout) or timeout <= 0):
            raise ValueError("case timeout must be finite and positive")
        if from_system is not None and (
            not isinstance(from_system, str) or not from_system.strip()
        ):
            raise ValueError("from_system must be a non-empty string")
        domains = domain if isinstance(domain, str) or domain is None else tuple(domain)
        for pack in (domains,) if isinstance(domains, str) else domains or ():
            validate_pack_id(pack)
        supplied_context = (
            context.model_dump() if isinstance(context, ResolutionContext) else context
        )
        object.__setattr__(self, "_input", capture(input))
        object.__setattr__(self, "_context", capture(supplied_context))
        object.__setattr__(
            self, "_typed_context", isinstance(context, ResolutionContext)
        )
        object.__setattr__(self, "_tags", capture(tags or {}))
        object.__setattr__(self, "domain", domains)
        object.__setattr__(self, "timeout", timeout)
        object.__setattr__(self, "from_system", from_system)
        object.__setattr__(self, "to", to)
        object.__setattr__(self, "expected", expected)
        object.__setattr__(
            self,
            "_projection",
            None if expected_projection is OMITTED else capture(expected_projection),
        )
        case_id = id if id is not None else f"resolve-{identity(self._request())}"
        validate_case_id(case_id)
        object.__setattr__(self, "id", case_id)

    @property
    def input(self) -> object:
        return restore(self._input)

    @property
    def context(self) -> ResolutionContext | dict[str, object] | None:
        value = restore(self._context)
        return ResolutionContext.model_validate(value) if self._typed_context else value

    @property
    def tags(self) -> Mapping[str, Scalar]:
        return restore(self._tags)

    @property
    def expected_projection(self) -> object:
        return restore(self._projection) if self._projection is not None else OMITTED

    def _request(self) -> tuple[object, ...]:
        return (
            "resolve",
            self._input,
            self.domain,
            self._context,
            self._typed_context,
            self.from_system,
            self.timeout,
            self.to,
        )

    def __repr__(self) -> str:
        return "Case(operation='resolve')"
