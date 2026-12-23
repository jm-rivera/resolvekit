"""Immutable public declarations for matching and decisions."""

from __future__ import annotations

import math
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
        object.__setattr__(self, "capabilities", freeze_capabilities(capabilities))


def freeze_capabilities(
    capabilities: Sequence[Capability], path: str = "capabilities"
) -> tuple[Capability, ...]:
    """Copy the ordered selection without consuming arbitrary iterables."""
    if not isinstance(capabilities, Sequence) or isinstance(
        capabilities, (str, bytes, bytearray)
    ):
        raise TypeError(
            "capabilities must be an ordered sequence of Capability objects"
        )
    selection = tuple(capabilities)
    for index, declaration in enumerate(selection):
        if not isinstance(declaration, Capability):
            raise TypeError(f"{path}[{index}] must be a Capability object")
    return selection
