"""Run one resolution call (``ResolveFlow``).

Owns literal and text dispatch, pipeline execution, and decision caching.
The facade hydrates results and attaches call provenance.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from resolvekit.core.engine.interfaces import _TIMEOUT_RESULT, PipelineResult
from resolvekit.core.engine.settle import settle_ranking
from resolvekit.core.errors import UnknownCodeSystemError
from resolvekit.core.explain.helpers import emit_pipeline_error
from resolvekit.core.linking.exact_code import check_deadline
from resolvekit.core.model import (
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)

if TYPE_CHECKING:
    from resolvekit.core.api.cache import _QueryCache
    from resolvekit.core.api.query.codes import CodeLookup
    from resolvekit.core.api.query.match_policy import MatchPolicy
    from resolvekit.core.api.query.matchers import MatcherCall, MatcherStep
    from resolvekit.core.api.query.prepare import QueryPreparer
    from resolvekit.core.engine.interfaces import ResolverBackend
    from resolvekit.core.explain import TraceSink
    from resolvekit.core.model import Query
    from resolvekit.core.model.matcher_answers import RowAnswers


class ResolveFlow:
    """Runs resolution for one resolver, which builds it once and reuses it.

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
        # Set once, by the loader, when the selection holds custom matchers.
        self.matchers: MatcherStep | None = None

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
        use_matchers: bool = True,
        matcher_answers: RowAnswers | None = None,
        matcher_call: MatcherCall | None = None,
        built: ResolutionResult | None = None,
        policy: MatchPolicy | None = None,
    ) -> ResolutionResult:
        """Resolve a row before hydration, reusing eligible decisions.

        *matcher_answers* gives the answers of a batch, or replays earlier ones,
        instead of asking again. *built* is an earlier decision to combine them
        with, instead of matching again. *matcher_call* holds earlier replies, so
        that this row asks its questions without calling the functions again. The
        caller applies *policy* to the decision. Here it only says what to ask and
        how to read the answers.
        """
        if (
            matcher_answers is not None
            and matcher_answers.decide_nothing
            and on_detailed is None
        ):
            # The built-in decision stands, so it can come from the cache. The
            # answers stay with this copy, for its explanation.
            result = self.decide(
                text,
                normalized_domain=normalized_domain,
                context=context,
                from_system=from_system,
                deadline=deadline,
                id_only=id_only,
                use_matchers=False,
            )
            result._matcher_answers = matcher_answers
            return result
        matchers = self.matchers if use_matchers and from_system is None else None
        # No tier admits a suggestion, so a call with min_tier asks for none.
        suggestions = policy is None or policy.weakest is None
        preferred = policy.preferred if policy is not None else None

        def run() -> ResolutionResult:
            if from_system is not None:
                return self._code_lookup.resolve(
                    text,
                    from_system,
                    domains=normalized_domain,
                    context=self._query_preparer.effective_context(context),
                    deadline=deadline,
                )
            if matchers is not None:
                return self._resolve_with_matchers(
                    text,
                    matchers,
                    normalized_domain=normalized_domain,
                    context=context,
                    deadline=deadline,
                    on_detailed=on_detailed,
                    trace_sink=trace_sink,
                    answers=matcher_answers,
                    call=matcher_call,
                    built=built,
                    suggestions=suggestions,
                    preferred=preferred,
                )
            return self._resolve_text(
                text,
                normalized_domain=normalized_domain,
                context=context,
                deadline=deadline,
                on_detailed=on_detailed,
                trace_sink=trace_sink,
            )

        # Detail capture and answers from a batch require a fresh decision.
        if (
            self._cache is not None
            and on_detailed is None
            and matcher_answers is None
            and matcher_call is None
            and len(text) <= self._max_query_length
        ):
            return self._cache.get_or_call(
                raw_text=text,
                context=context,
                domains=normalized_domain,
                from_system=from_system,
                inner=run,
                id_only=id_only,
                deadline=deadline,
                matcher_key=None
                if matchers is None
                else (matchers.suggests and suggestions, preferred or None),
            )
        return run()

    def _resolve_with_matchers(
        self,
        text: str,
        matchers: MatcherStep,
        *,
        normalized_domain: frozenset[str] | None,
        context: ResolutionContext | None,
        deadline: float | None,
        on_detailed: Callable[[Query, PipelineResult], None] | None,
        trace_sink: TraceSink | None,
        answers: RowAnswers | None,
        call: MatcherCall | None,
        built: ResolutionResult | None,
        suggestions: bool,
        preferred: frozenset[tuple[str | None, str]] | None,
    ) -> ResolutionResult:
        """Ask the custom matchers, run the built-in matching and combine both."""
        from resolvekit.core.util.normalization import NormalizationError

        try:
            query, ctx = self._query_preparer.prepare_query(
                text, context, normalized_domain
            )
        except NormalizationError:
            return self._query_preparer.invalid_query_result()

        row = (query, ctx)
        trace = trace_sink if trace_sink is not None else matchers.trace_sink
        try:
            if answers is None:
                (answers,) = matchers.ask(
                    [row],
                    suggestions=suggestions,
                    deadline=deadline,
                    trace=trace,
                    call=call,
                )
            if preferred is not None:
                answers = replace(answers, preferred=preferred)
            if answers.failed is not None:
                result = _error(ReasonCode.MATCHER_FAILED)
            elif answers.unreadable:
                result = _error(ReasonCode.INTERNAL_ERROR)
            else:
                if answers.settled is not None and on_detailed is None:
                    details = PipelineResult(result=answers.settled)
                elif built is not None:
                    details = PipelineResult(result=built)
                else:
                    details = self._runner.resolve_detailed(
                        matchers.open_query(row, answers),
                        ctx,
                        deadline=deadline,
                        trace_sink=trace_sink,
                    )
                    details.result = self._prefer_group(details.result)
                if answers.settled is None or on_detailed is not None:
                    details = matchers.settle(
                        row, answers, details, trace=trace, deadline=deadline
                    )
                if answers.ranking is not None:
                    details = settle_ranking(
                        details,
                        answers.ranking,
                        get_entity=self._code_lookup.get_entity,
                    )
                check_deadline(deadline)
                if on_detailed is not None:
                    on_detailed(query, details)
                result = details.result
        except TimeoutError:
            result = _TIMEOUT_RESULT
        except UnknownCodeSystemError:
            raise
        except Exception as error:
            # A failing store is an error result here, as in the runner.
            emit_pipeline_error(trace, error)
            result = _error(ReasonCode.INTERNAL_ERROR)
        result = result.model_copy(update={"query_text": text})
        result._matcher_answers = answers
        return result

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


def _error(reason: ReasonCode) -> ResolutionResult:
    return ResolutionResult(status=ResolutionStatus.ERROR, reasons=(reason,))
