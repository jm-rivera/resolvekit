"""Query-level LRU cache for ``Resolver.resolve()``.

Each ``_QueryCache`` instance owns a cached lookup keyed by
``(raw_text, context_key, today, domains, from_system, matcher_key)``
where ``context_key`` is ``context._cache_key()``, a stable tuple built from
the content. Two structurally equal ``ResolutionContext`` objects therefore
share one cache entry. Per-row bulk context requires this, because it constructs
a fresh instance for each unique row signature. ``today`` is None unless the
context has ``parent_ids``.

The key preserves case for sources such as the geo short-input gate, where
``"US"`` and ``"us"`` can produce different decisions. It preserves whitespace
for sources that report the raw input as matched evidence.

``resolve_explained()`` bypasses the cache because its scorecard contract is
per-call.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from datetime import date
from threading import Lock
from typing import TYPE_CHECKING, NamedTuple

from resolvekit.core.model import ResolutionContext, ResolutionStatus

if TYPE_CHECKING:
    from resolvekit.core.model import CandidateSummary, ResolutionResult


_DEFAULT_KEY = ResolutionContext()._cache_key()


class CacheInfo(NamedTuple):
    """Snapshot of query-cache statistics.

    Mirrors the shape of :func:`functools.lru_cache`'s ``_CacheInfo`` for
    familiarity.

    Attributes:
        hits: Number of cache hits since creation or last clear.
        misses: Number of cache misses since creation or last clear.
        maxsize: Maximum number of entries (same as the ``cache_size``
            constructor argument).
        currsize: Current number of entries in the cache.
    """

    hits: int
    misses: int
    maxsize: int | None
    currsize: int


def _detach_candidates(
    candidates: tuple[CandidateSummary, ...],
) -> tuple[CandidateSummary, ...]:
    return tuple(
        candidate.model_copy(update={"key_features": candidate.key_features.copy()})
        for candidate in candidates
    )


def _detach_mutables(result: ResolutionResult) -> ResolutionResult:
    """Copy everything mutable that a caller can reach from *result*.

    The caller's ``min_tier`` and ``prefer_types`` can promote a candidate that
    is not listed, or replace the result with the one from before a place yielded.
    """
    updates = {}
    if result.candidates:
        updates["candidates"] = _detach_candidates(result.candidates)
    if result.trace is not None:
        updates["trace"] = result.trace.model_copy(deep=True)
    detached = result.model_copy(update=updates)
    # Read as one mapping, because Pydantic looks up each private attribute slowly
    # and this runs on every cached call.
    private = result.__pydantic_private__ or {}
    if unlisted := private.get("_unlisted_exact"):
        detached._unlisted_exact = _detach_candidates(unlisted)
    if place := private.get("_before_yield"):
        detached._before_yield = _detach_mutables(place)
    return detached


class _QueryCache:
    """Bounded LRU whose misses compute independently of cache state."""

    def __init__(self, *, maxsize: int) -> None:
        self._maxsize = max(0, maxsize)
        self._entries: OrderedDict[
            tuple[
                str,
                tuple[object, ...],
                date | None,
                frozenset[str] | None,
                str | None,
                Hashable,
            ],
            ResolutionResult,
        ] = OrderedDict()
        self._lock = Lock()
        self._generation = 0
        self._hits = 0
        self._misses = 0

    def reset_after_fork(self) -> None:
        """Drop entries another thread may have been changing at the fork."""
        self._lock = Lock()
        self._entries.clear()

    def get_or_call(
        self,
        *,
        raw_text: str,
        context: ResolutionContext | None,
        domains: frozenset[str] | set[str] | None,
        inner: Callable[[], ResolutionResult],
        id_only: bool = False,
        from_system: str | None = None,
        deadline: float | None = None,
        matcher_key: Hashable = None,
    ) -> ResolutionResult:
        """Return a cached result or call *inner* and cache the result.

        Keyed on raw text (not normalized) so case-sensitive source decisions
        don't collide: ``"US"`` and ``"us"`` are distinct cache entries.

        Domains participate in the key so EXPLICIT/HYBRID routing modes don't
        leak a result from one domain set to a sibling call with a different
        domain set. An empty scope can exclude all packs for explicit codes,
        while ``None`` allows all packs.

        *matcher_key* separates decisions that differ in the custom matchers they
        ask or in how they read the answers. It is None for a call that asks none.

        The key leaves out *deadline* because a decision finished in time is the
        same one an untimed call would reach. A late decision may rest on
        truncated evidence, so it is returned but not stored.
        """
        domain_key = frozenset(domains) if domains is not None else None
        ctx_key = _DEFAULT_KEY if context is None else context._cache_key()
        # The members of a parent group are those of today if there is no date.
        today = date.today() if context and context.parent_ids else None
        key = (raw_text, ctx_key, today, domain_key, from_system, matcher_key)
        with self._lock:
            result = self._entries.get(key)
            generation = self._generation
            if result is None:
                self._misses += 1
            else:
                self._hits += 1
                self._entries.move_to_end(key)

        if result is None:
            result = inner()
            # Exact collisions retain an unbounded candidate list for exceptions.
            # Don't cache or share it with another caller.
            if from_system is not None and result.status is ResolutionStatus.AMBIGUOUS:
                return result
            if (
                self._maxsize
                and result.status != ResolutionStatus.ERROR
                and not result._pack_failures
                and result.entity is None
                and (deadline is None or time.monotonic() < deadline)
            ):
                with self._lock:
                    if generation == self._generation and key not in self._entries:
                        self._entries[key] = result
                        if len(self._entries) > self._maxsize:
                            self._entries.popitem(last=False)

        if id_only and result.is_resolved and result._before_yield is None:
            # Even internal projections get their own shell. A successful ID
            # never needs mutable feature maps, trace data or candidate details.
            return result.model_copy(update={"candidates": (), "trace": None})
        return _detach_mutables(result)

    def info(self) -> CacheInfo:
        """Return a snapshot of cache statistics."""
        with self._lock:
            return CacheInfo(
                self._hits, self._misses, self._maxsize, len(self._entries)
            )

    def clear(self) -> None:
        """Evict all cached entries and reset hit/miss counters."""
        with self._lock:
            self._entries.clear()
            self._generation += 1
            self._hits = 0
            self._misses = 0
