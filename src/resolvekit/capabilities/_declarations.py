"""Immutable public declarations for matching and decisions."""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from numbers import Real


class Capability:
    """A declaration of matching behavior or decision policy."""

    __slots__ = ()


@dataclass(frozen=True, slots=True)
class ExactMatching(Capability):
    """Look up eligible stored codes, names and aliases."""


@dataclass(frozen=True, slots=True)
class FullTextSearch(Capability):
    """Retrieve candidates through the domain's full-text index."""


@dataclass(frozen=True, slots=True)
class FuzzyMatching(Capability):
    """Enable the domain's approximate retrieval and reranking together."""


@dataclass(frozen=True, slots=True)
class DefaultMatching(Capability):
    """Use each target pack's current default matching recipe."""


@dataclass(frozen=True, slots=True)
class ConfidenceThreshold(Capability):
    """Set the ordinary decision threshold on a target pack's score scale."""

    value: float

    def __post_init__(self) -> None:
        value = self.value
        if (
            isinstance(value, bool)
            or not isinstance(value, Real)
            or not 0 <= value <= 1
            or not math.isfinite(value)
        ):
            raise ValueError(
                f"ConfidenceThreshold requires a finite real number in [0, 1], got {value!r}"
            )
        # Normalize numeric subclasses and negative zero for serialization.
        object.__setattr__(self, "value", float(value) or 0.0)


@dataclass(frozen=True, slots=True, init=False)
class ForDomain(Capability):
    """Contribute an explicit group to a single active domain."""

    domain: str
    capabilities: tuple[Capability, ...]

    def __init__(self, domain: str, capabilities: Sequence[Capability]) -> None:
        if not isinstance(domain, str) or not domain.strip():
            raise ValueError(
                f"ForDomain requires a nonempty domain name, got {domain!r}"
            )
        object.__setattr__(self, "domain", domain)
        object.__setattr__(self, "capabilities", _copy_selection(capabilities))


class CompositeCapability(Capability, ABC):
    """Provide one pure expansion into an ordered tuple of declarations."""

    __slots__ = ()

    @abstractmethod
    def expand(self) -> tuple[Capability, ...]:
        """Return the declarations this capability contributes."""


@dataclass(frozen=True, slots=True)
class _ExpandedComposite(CompositeCapability):
    label: str
    declarations: tuple[Capability, ...]

    def expand(self) -> tuple[Capability, ...]:
        return self.declarations


_MAX_EXPANSION_DEPTH = 32
_MAX_EXPANSION_NODES = 1024


def capability_label(declaration: Capability) -> str:
    """Return the label of the original declaration, including frozen composites."""
    if isinstance(declaration, _ExpandedComposite):
        return declaration.label
    return type(declaration).__name__


class _FrozenCapabilities(tuple[Capability, ...]):
    """Only whole, checked selections can skip a subsequent expansion pass."""

    __slots__ = ()


def freeze_capabilities(capabilities: Sequence[Capability]) -> tuple[Capability, ...]:
    """Copy the selection and snapshot each pure composite expansion."""
    if isinstance(capabilities, _FrozenCapabilities):
        return capabilities
    seen: set[int] = set()
    count = 0

    def freeze(declaration: Capability, path: str) -> Capability:
        nonlocal count
        count += 1
        if count > _MAX_EXPANSION_NODES or len(seen) >= _MAX_EXPANSION_DEPTH:
            raise ValueError(f"Capability expansion limit exceeded at {path}")
        if id(declaration) in seen:
            raise ValueError(f"Cycle in capability expansion at {path}")
        if not isinstance(declaration, (ForDomain, CompositeCapability)):
            return declaration
        seen.add(id(declaration))
        try:
            if isinstance(declaration, ForDomain):
                frozen = freeze_children(
                    declaration.capabilities, f"{path}({declaration.domain!r})"
                )
                return ForDomain(declaration.domain, frozen)
            children = declaration.expand()
            if not isinstance(children, tuple):
                raise TypeError(
                    f"Composite expansion at {path} must return a tuple of Capability objects"
                )
            return _ExpandedComposite(
                capability_label(declaration), freeze_children(children, path)
            )
        finally:
            seen.remove(id(declaration))

    def freeze_children(
        items: Sequence[Capability], path: str
    ) -> tuple[Capability, ...]:
        selection = _copy_selection(items, path)
        return tuple(
            freeze(child, f"{path}[{index}] → {capability_label(child)}")
            for index, child in enumerate(selection)
        )

    return _FrozenCapabilities(freeze_children(capabilities, "capabilities"))


def _copy_selection(
    capabilities: Sequence[Capability], path: str = "capabilities"
) -> tuple[Capability, ...]:
    """Copy the ordered selection without consuming arbitrary iterables."""
    if not isinstance(capabilities, Sequence) or isinstance(
        capabilities, (str, bytes, bytearray)
    ):
        raise TypeError(
            "capabilities must be an ordered sequence of Capability objects"
        )
    if len(capabilities) > _MAX_EXPANSION_NODES:
        raise ValueError(f"Capability expansion limit exceeded at {path}")
    selection = tuple(capabilities)
    for index, declaration in enumerate(selection):
        if not isinstance(declaration, Capability):
            raise TypeError(f"{path}[{index}] must be a Capability object")
    return selection
