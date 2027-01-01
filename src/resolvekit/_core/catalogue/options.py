"""Resolved construction settings shared by initial opens and catalogue peers."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from numbers import Real
from typing import TYPE_CHECKING, TypedDict

from resolvekit._core.util.normalization import TextNormalizer

if TYPE_CHECKING:
    from resolvekit._core.explain.sink import TraceSink
    from resolvekit._core.store.sqlite import SQLiteTuning
    from resolvekit._core.util.sentinel import SentinelBlocklist
    from resolvekit.capabilities import Capability


# What to write instead of each removed constructor argument and recipe field.
REMOVED_OPTIONS = {
    "confidence_threshold": (
        "compare result.score with your threshold, or limit the kinds of match with "
        "min_tier= on a call, which takes no number"
    ),
    "default_to": 'use Resolver.to("iso3"), which returns a view with that output',
    "on_missing": "pass on_no_value to Resolver.to()",
    "routing_mode": "every loaded domain is searched, and domain= limits a call",
}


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

    trace: bool | TraceSink
    normalizer: TextNormalizer | None
    max_query_length: int
    cache_size: int
    sqlite_tuning: SQLiteTuning | None
    default_timeout: float | None
    sentinel_blocklist: SentinelBlocklist | None
    warm: bool


@dataclass(frozen=True, slots=True)
class OpenOptions:
    """Own values across opens while preserving explicitly supplied collaborators."""

    trace: bool | TraceSink
    normalizer: TextNormalizer | None
    max_query_length: int
    cache_size: int
    sqlite_tuning: SQLiteTuning | None
    default_timeout: float | None
    sentinel_blocklist: SentinelBlocklist | None
    warm: bool
    # None selects pack defaults.
    capabilities: tuple[Capability, ...] | None = None

    def __post_init__(self) -> None:
        if self.max_query_length < 1:
            raise ValueError(
                f"max_query_length must be at least 1; got {self.max_query_length!r}"
            )
        if self.default_timeout is not None:
            budget = check_timeout(self.default_timeout, name="default_timeout")
            object.__setattr__(self, "default_timeout", budget)

    def factory_kwargs(self, *, reopening: bool = False) -> ResolverLoadOptions:
        """Adapt back to the public API without sharing mutable defaults or caches."""
        normalizer = self.normalizer
        if reopening and type(normalizer) is TextNormalizer:
            normalizer = TextNormalizer(normalizer._profile)
        options = ResolverLoadOptions(
            trace=self.trace,
            normalizer=normalizer,
            max_query_length=self.max_query_length,
            cache_size=self.cache_size,
            sqlite_tuning=self.sqlite_tuning,
            default_timeout=self.default_timeout,
            sentinel_blocklist=self.sentinel_blocklist,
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
