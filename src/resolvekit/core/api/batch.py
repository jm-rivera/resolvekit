"""Compatibility collaborator for internal callers resolving a list of queries."""

from __future__ import annotations

import weakref
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from resolvekit.core.api.loading import _normalize_domain
from resolvekit.core.model import (
    ResolutionContext,
    ResolutionResult,
    ResolutionResultList,
)

if TYPE_CHECKING:
    from resolvekit.core.explain.protocol import Explainer


class BatchResolver:
    def __init__(self, *, default_timeout: float | None) -> None:
        self._default_timeout = default_timeout

    def resolve_many_internal(
        self,
        texts: list[str],
        *,
        domain: str | list[str] | None = None,
        context: ResolutionContext | Sequence[ResolutionContext | None] | None = None,
        include_entity: bool = False,
        timeout: float | None = None,
        resolve_inner_fn: Callable[..., ResolutionResult],
        explainer_ref_factory: Callable[[], weakref.ref[Explainer]],
    ) -> ResolutionResultList:
        """Resolve multiple texts for internal callers.

        Runs a serial loop with per-batch deduplication.  Identical
        ``(text, context)`` pairs are resolved once and reused.

        ``resolve_inner_fn`` is ``Resolver._resolve_inner`` (bound method).
        ``explainer_ref_factory`` is ``lambda: weakref.ref(resolver)`` — called
        once to produce the per-batch weakref.
        """
        effective_timeout = timeout if timeout is not None else self._default_timeout
        if effective_timeout is not None and effective_timeout <= 0:
            raise ValueError("timeout must be positive")

        from resolvekit.core.model import ResolutionContext as _ResolutionContext

        if context is None:
            contexts: list[ResolutionContext | None] = [None] * len(texts)
        elif isinstance(context, _ResolutionContext):
            contexts = [context] * len(texts)
        else:
            if len(context) != len(texts):
                raise ValueError(
                    f"contexts length ({len(context)}) must match "
                    f"texts length ({len(texts)})"
                )
            contexts = list(context)

        normalized_domain = _normalize_domain(domain)

        # One weakref reused across all results in the batch — avoids per-result allocation.
        _self_ref: weakref.ref[Explainer] = explainer_ref_factory()

        dedup_cache: dict[tuple[str, tuple], ResolutionResult] = {}  # type: ignore[type-arg]
        results: list[ResolutionResult] = []
        for text, ctx in zip(texts, contexts, strict=True):
            ctx_part: tuple = () if ctx is None else ctx._cache_key()  # type: ignore[union-attr]
            cache_key: tuple[str, tuple] | None = (
                (text, ctx_part) if isinstance(text, str) else None
            )  # type: ignore[type-arg]
            if cache_key is not None and cache_key in dedup_cache:
                results.append(dedup_cache[cache_key])
                continue
            result = resolve_inner_fn(
                text,
                normalized_domain=normalized_domain,
                context=ctx,
                include_entity=include_entity,
                timeout=effective_timeout,
                _self_ref=_self_ref,
            )
            if cache_key is not None:
                dedup_cache[cache_key] = result
            results.append(result)
        return ResolutionResultList(results)
