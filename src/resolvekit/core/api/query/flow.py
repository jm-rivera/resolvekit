"""ResolveFlow — per-call resolution orchestrator.

Owns literal and text dispatch, pipeline execution, and decision caching.
The facade hydrates results and attaches call provenance.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from resolvekit.core.model import (
    ResolutionContext,
    ResolutionResult,
)

if TYPE_CHECKING:
    from resolvekit.core.api.cache import _QueryCache
    from resolvekit.core.api.query.codes import CodeLookup
    from resolvekit.core.api.query.prepare import QueryPreparer
    from resolvekit.core.engine.interfaces import PipelineResult, ResolverBackend
    from resolvekit.core.explain import TraceSink
    from resolvekit.core.model import Query


class ResolveFlow:
    """Per-call resolution orchestrator.

    Constructed once in ``Resolver.__init__`` and reused across all calls.

    Args:
        runner: ``ResolverBackend`` for the hot resolve/get_entity paths.
        query_preparer: ``QueryPreparer`` for normalize/prepare/invalid helpers.
        prefer_group: Apply the group-preference tiebreak after detail capture.
        code_lookup: ``CodeLookup`` for explicit code systems.
        cache: Shared decision cache, if enabled.
        max_query_length: Upper bound on the raw input length eligible for caching.
    """

    def __init__(
        self,
        *,
        runner: ResolverBackend,
        query_preparer: QueryPreparer,
        prefer_group: Callable[[ResolutionResult], ResolutionResult],
        code_lookup: CodeLookup,
        cache: _QueryCache | None,
        max_query_length: int,
    ) -> None:
        self._runner = runner
        self._query_preparer = query_preparer
        self._prefer_group = prefer_group
        self._code_lookup = code_lookup
        self._cache = cache
        self._max_query_length = max_query_length

    def decide(
        self,
        text: str,
        *,
        normalized_domain: frozenset[str] | None,
        context: ResolutionContext | None,
        from_system: str | None,
        deadline: float | None = None,
        on_detailed: Callable[[Query, PipelineResult], None] | None = None,
        trace_sink: TraceSink | None = None,
        id_only: bool = False,
    ) -> ResolutionResult:
        """Resolve a row before hydration, reusing eligible decisions."""

        def run() -> ResolutionResult:
            if from_system is not None:
                return self._code_lookup.resolve(
                    text,
                    from_system,
                    domains=normalized_domain,
                    context=self._query_preparer.effective_context(context),
                    deadline=deadline,
                )
            return self._resolve_text(
                text,
                normalized_domain=normalized_domain,
                context=context,
                deadline=deadline,
                on_detailed=on_detailed,
                trace_sink=trace_sink,
            )

        # Timed calls and per-call detail capture require a fresh decision.
        if (
            self._cache is not None
            and deadline is None
            and on_detailed is None
            and len(text) <= self._max_query_length
        ):
            return self._cache.get_or_call(
                raw_text=text,
                context=context,
                domains=normalized_domain,
                from_system=from_system,
                inner=run,
                id_only=id_only,
            )
        return run()

    def _resolve_text(
        self,
        text: str,
        *,
        normalized_domain: frozenset[str] | None,
        context: ResolutionContext | None,
        deadline: float | None = None,
        on_detailed: Callable[[Query, PipelineResult], None] | None = None,
        trace_sink: TraceSink | None = None,
    ) -> ResolutionResult:
        """Resolve a validated row, collecting pipeline details only on request."""
        from resolvekit.core.util.normalization import NormalizationError

        try:
            query, ctx = self._query_preparer.prepare_query(
                text, context, normalized_domain
            )
        except NormalizationError:
            return self._query_preparer.invalid_query_result()

        if on_detailed is None:
            result = self._runner.resolve(query, ctx, deadline=deadline)
        else:
            details = self._runner.resolve_detailed(
                query, ctx, deadline=deadline, trace_sink=trace_sink
            )
            on_detailed(query, details)
            result = details.result
        return self._prefer_group(result.model_copy(update={"query_text": text}))
