"""Cases and expected decisions for scalar resolution."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import ConfigDict, StrictInt, with_config

from resolvekit._core.api.query.context import _normalize_domain
from resolvekit._core.api.query.match_policy import (
    MinTier,
    TypePreference,
    match_policy_options,
)
from resolvekit._core.config import UNSET, _Unset
from resolvekit._core.entity_types import check_entity_types
from resolvekit._core.model import ResolutionContext
from resolvekit._core.model.entity_attributes import validate_pivot_target
from resolvekit.evals._inputs.values import Scalar, capture, evidence_id, restore

CaseId = str | StrictInt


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


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True, slots=True, kw_only=True)
class Resolved:
    """A canonical entity qualified by its resolver pack."""

    pack_id: str
    entity_id: str
    kind: Literal["resolved"] = "resolved"

    def __post_init__(self) -> None:
        validate_pack_id(self.pack_id)
        validate_entity_id(self.entity_id)


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True, slots=True, init=False)
class Ambiguous:
    """An ambiguous decision with optional required qualified candidates."""

    includes: tuple[Resolved, ...] = ()
    kind: Literal["ambiguous"] = "ambiguous"

    def __init__(self, includes: Iterable[Resolved] = ()) -> None:
        object.__setattr__(self, "includes", tuple(includes))
        object.__setattr__(self, "kind", "ambiguous")
        self.__post_init__()

    def __post_init__(self) -> None:
        identities = self.includes
        if any(not isinstance(item, Resolved) for item in identities):
            raise TypeError("Ambiguous.includes must contain Resolved identities")
        if len(set(identities)) != len(identities):
            raise ValueError("Ambiguous.includes contains duplicate identities")


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True, slots=True)
class NoMatch:
    """An ordinary abstention from a valid unblocked query."""

    kind: Literal["no_match"] = "no_match"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True, slots=True)
class InvalidInput:
    """A missing or invalid scalar query."""

    kind: Literal["invalid_input"] = "invalid_input"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True, slots=True)
class Blocked:
    """An input intercepted by the resolver sentinel blocklist."""

    kind: Literal["blocked"] = "blocked"


Expectation = Resolved | Ambiguous | NoMatch | InvalidInput | Blocked


class _Omitted:
    pass


OMITTED = _Omitted()


# The parts of a request, in the order in which _CaseInput._init_request() takes them.
_REQUEST_PARTS = (
    "operation",
    "input",
    "domain",
    "context",
    "type of context",
    "timeout",
)
_OPTIONS = {
    "resolve": ("from_system", "to"),
    "parse": ("min_score",),
    "suggest": ("entity_type", "fuzzy", "top_k"),
}


def request_parts(evidence: str) -> dict[str, str]:
    """Return the captured value of each argument in the request of a case."""
    request = restore(evidence)
    names = (*_REQUEST_PARTS, *_OPTIONS[request[0]])
    rules = request[len(names) :]
    # Only a case with rules, such as min_tier, has them at the end.
    parts = dict(zip(names, request, strict=False)) | (rules[0] if rules else {})
    return {name: capture(value) for name, value in parts.items()}


@dataclass(frozen=True, slots=True, init=False, repr=False)
class _CaseInput:
    id: CaseId
    domain: str | tuple[str, ...] | None
    timeout: float | None
    _input: str
    _context: str
    _typed_context: bool
    _request_evidence: str
    _tags: str

    def _init_input(
        self,
        *,
        input: object,
        domain: str | Sequence[str] | None,
        context: ResolutionContext | Mapping[str, object] | None,
        timeout: float | None,
        tags: Mapping[str, Scalar] | None,
    ) -> None:
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (float, int))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("case timeout must be finite and positive")
        if domain is not None and not isinstance(domain, Sequence):
            raise ValueError("domain must be a name or sequence of names")
        if context is not None and not isinstance(
            context, (Mapping, ResolutionContext)
        ):
            raise ValueError("context must be a mapping or ResolutionContext")
        if tags is not None and not isinstance(tags, Mapping):
            raise ValueError("tags must be a mapping")
        domains = domain if isinstance(domain, str) or domain is None else tuple(domain)
        for pack in (domains,) if isinstance(domains, str) else domains or ():
            validate_pack_id(pack)
        _normalize_domain(domains)
        supplied_context = (
            # A context field added later then leaves saved reports comparable.
            context.model_dump(exclude_defaults=True)
            if isinstance(context, ResolutionContext)
            else context or None
        )
        if tags is not None and any(
            not isinstance(key, str)
            or (value is not None and not isinstance(value, (str, bool, int, float)))
            or (isinstance(value, float) and not math.isfinite(value))
            for key, value in tags.items()
        ):
            raise ValueError(
                "tags must map string names to finite scalar values or None"
            )
        object.__setattr__(self, "_input", capture(input))
        object.__setattr__(self, "_context", capture(supplied_context))
        object.__setattr__(
            self, "_typed_context", isinstance(context, ResolutionContext)
        )
        object.__setattr__(self, "_tags", capture(tags or {}))
        object.__setattr__(self, "domain", domains)
        object.__setattr__(self, "timeout", timeout)

    def _init_request(
        self, case_id: CaseId | None, operation: str, *options: object
    ) -> None:
        request = (
            operation,
            self._input,
            self.domain,
            self._context,
            self._typed_context,
            self.timeout,
            *options,
        )
        object.__setattr__(self, "_request_evidence", capture(request))
        value = (
            case_id
            if case_id is not None
            else f"{operation}-{evidence_id(self._request_evidence)}"
        )
        validate_case_id(value)
        object.__setattr__(self, "id", value)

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
    def _call_domain(self) -> str | list[str] | None:
        return list(self.domain) if isinstance(self.domain, tuple) else self.domain


@dataclass(frozen=True, slots=True, init=False, repr=False)
class Case(_CaseInput):
    """An individual lookup with optional projection and independent slice tags."""

    expected: Expectation | str
    from_system: str | None
    to: str | None
    min_tier: MinTier | None
    prefer_types: tuple[str, ...] | None | _Unset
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
        min_tier: MinTier | None = None,
        prefer_types: TypePreference = UNSET,
        tags: Mapping[str, Scalar] | None = None,
    ) -> None:
        if isinstance(expected, str):
            validate_entity_id(expected)
        elif not isinstance(
            expected, (Resolved, Ambiguous, NoMatch, InvalidInput, Blocked)
        ):
            raise ValueError("case requires an explicit expected decision")
        if to is not None:
            if not isinstance(to, str):
                raise ValueError("to must be a string")
            validate_pivot_target(to)
        if from_system is not None and (
            not isinstance(from_system, str) or not from_system.strip()
        ):
            raise ValueError("from_system must be a non-empty string")
        match_policy_options(min_tier, None)
        # Sorted, so that the order of the types does not change the case ID.
        preferred = (
            prefer_types
            if prefer_types is None or isinstance(prefer_types, _Unset)
            else tuple(
                sorted(check_entity_types(prefer_types, argument="prefer_types"))
            )
        )
        rules: dict[str, object] = {}
        if min_tier is not None:
            rules["min_tier"] = min_tier
        if not isinstance(preferred, _Unset):
            rules["prefer_types"] = preferred
        self._init_input(
            input=input, domain=domain, context=context, timeout=timeout, tags=tags
        )
        object.__setattr__(self, "min_tier", min_tier)
        object.__setattr__(self, "prefer_types", preferred)
        object.__setattr__(self, "from_system", from_system)
        object.__setattr__(self, "to", to)
        object.__setattr__(self, "expected", expected)
        object.__setattr__(
            self,
            "_projection",
            None if expected_projection is OMITTED else capture(expected_projection),
        )
        # Appended only when set: a case without rules keeps its ID and contract.
        self._init_request(id, "resolve", from_system, to, *((rules,) if rules else ()))

    @property
    def expected_projection(self) -> object:
        return restore(self._projection) if self._projection is not None else OMITTED

    def __repr__(self) -> str:
        return "Case(operation='resolve')"
