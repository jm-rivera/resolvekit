"""Resolved construction settings shared by initial opens and catalogue peers."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from numbers import Real
from typing import TYPE_CHECKING, Literal, TypedDict

from resolvekit.core.util.normalization import TextNormalizer

if TYPE_CHECKING:
    from resolvekit.capabilities import Capability
    from resolvekit.core.engine.router import RoutingMode
    from resolvekit.core.explain.sink import TraceSink
    from resolvekit.core.store.sqlite import SQLiteTuning
    from resolvekit.core.util.sentinel import SentinelBlocklist


# Replaces the removed confidence_threshold argument and recipe field.
THRESHOLD_REPLACEMENT = "capabilities=[DefaultMatching(), ConfidenceThreshold(...)]"


def check_timeout(value: object, *, name: str = "timeout") -> float:
    """Return a time budget as a float, or raise if it is not usable."""
    if (
        isinstance(value, bool)
        or not isinstance(value, Real)
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(
            f"{name} must be a positive finite number of seconds; got {value!r}"
        )
    # Adding a NumPy float32 to the clock would round the deadline.
    return float(value)


class MatchingOptions(TypedDict, total=False):
    capabilities: Sequence[Capability]


class ResolverLoadOptions(MatchingOptions):
    """Keyword arguments at the public factory dispatch boundary."""

    routing_mode: RoutingMode
    trace: bool | TraceSink
    normalizer: TextNormalizer | None
    max_query_length: int
    cache_size: int
    sqlite_tuning: SQLiteTuning | None
    default_timeout: float | None
    sentinel_blocklist: SentinelBlocklist | None
    default_to: str | list[str] | None
    on_missing: Literal["raise", "null", "auto"]
    warm: bool


@dataclass(frozen=True, slots=True)
class OpenOptions:
    """Own values across opens while preserving explicitly supplied collaborators."""

    routing_mode: RoutingMode
    trace: bool | TraceSink
    normalizer: TextNormalizer | None
    max_query_length: int
    cache_size: int
    sqlite_tuning: SQLiteTuning | None
    default_timeout: float | None
    sentinel_blocklist: SentinelBlocklist | None
    default_to: str | tuple[str, ...] | None
    on_missing: Literal["raise", "null", "auto"]
    warm: bool
    # None selects pack defaults.
    capabilities: tuple[Capability, ...] | None = None

    def __post_init__(self) -> None:
        if self.default_timeout is not None:
            budget = check_timeout(self.default_timeout, name="default_timeout")
            object.__setattr__(self, "default_timeout", budget)

    def factory_kwargs(self, *, reopening: bool = False) -> ResolverLoadOptions:
        """Adapt back to the public API without sharing mutable defaults or caches."""
        normalizer = self.normalizer
        if reopening and type(normalizer) is TextNormalizer:
            normalizer = TextNormalizer(normalizer._profile)
        target = self.default_to
        options = ResolverLoadOptions(
            routing_mode=self.routing_mode,
            trace=self.trace,
            normalizer=normalizer,
            max_query_length=self.max_query_length,
            cache_size=self.cache_size,
            sqlite_tuning=self.sqlite_tuning,
            default_timeout=self.default_timeout,
            sentinel_blocklist=self.sentinel_blocklist,
            default_to=list(target) if isinstance(target, tuple) else target,
            on_missing=self.on_missing,
            warm=self.warm,
        )
        if reopening or self.capabilities is not None:
            # A reopen always names its selection, so a from_datapacks override
            # cannot substitute its own default.
            from resolvekit.capabilities import DefaultMatching

            options["capabilities"] = (
                (DefaultMatching(),) if self.capabilities is None else self.capabilities
            )
        return options
