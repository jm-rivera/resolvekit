"""Run one resolution call (``ResolveFlow``).

Owns literal and text dispatch, pipeline execution, and decision caching.
The facade hydrates results and attaches call provenance.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from resolvekit.core.engine.interfaces import _TIMEOUT_RESULT, PipelineResult
from resolvekit.core.engine.settle import settle_reranking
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
    from resolvekit.core.api.query.capabilities import CapabilityCall, CapabilityStep
    from resolvekit.core.api.query.codes import CodeLookup
    from resolvekit.core.api.query.match_policy import MatchPolicy
    from resolvekit.core.api.query.prepare import QueryPreparer
    from resolvekit.core.engine.interfaces import ResolverBackend
    from resolvekit.core.explain import TraceSink
    from resolvekit.core.model import Query
    from resolvekit.core.model.capability_answers import RowAnswers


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
        # Set once, by the loader, when the selection holds custom capabilities.
        self.capabilities: CapabilityStep | None = None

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
        use_capabilities: bool = True,
        capability_answers: RowAnswers | None = None,
        capability_call: CapabilityCall | None = None,
        built: ResolutionResult | None = None,
        policy: MatchPolicy | None = None,
    ) -> ResolutionResult:
        """Resolve a row before hydration, reusing eligible decisions.

        *capability_answers* gives the answers of a batch, or replays earlier ones,
        instead of asking again. *built* is an earlier decision to combine them
        with, instead of matching again. *capability_call* holds earlier replies, so
        that this row asks its questions without calling the functions again. The
        caller applies *policy* to the decision. Here it only says what to ask and
        how to read the answers.
        """
        if (
            capability_answers is not None
            and capability_answers.decide_nothing
            and capability_answers.settled is None
            and on_detailed is None
        ):
            # The built-in decision stands, so it can come from the cache. The
            # answers stay with this copy, for its explanation.
            result = (
                built.model_copy(update={"query_text": text})
                if built is not None
                else self.decide(
                    text,
                    normalized_domain=normalized_domain,
                    context=context,
                    from_system=from_system,
                    deadline=deadline,
                    id_only=id_only,
                    use_capabilities=False,
                )
            )
            result._capability_answers = capability_answers
            return result
        capabilities = self.capabilities if use_capabilities else None
        if from_system is not None and capabilities and not capabilities.overrides:
            capabilities = None
        if capabilities is not None:
            capabilities.prepare()

        def run() -> ResolutionResult:
            if capabilities is not None:
                return self._resolve_with_capabilities(
                    text,
                    capabilities,
                    normalized_domain=normalized_domain,
                    context=context,
                    from_system=from_system,
                    deadline=deadline,
                    on_detailed=on_detailed,
                    trace_sink=trace_sink,
                    answers=capability_answers,
                    call=capability_call,
                    built=built,
                    policy=policy,
                )
            if from_system is not None:
                return self._look_up_code(
                    text,
                    from_system,
                    normalized_domain=normalized_domain,
                    context=context,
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

        # Detail capture and answers from a batch require a fresh decision.
        if (
            self._cache is not None
            and on_detailed is None
            and capability_answers is None
            and capability_call is None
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
                capability_key=None
                if capabilities is None
                else capabilities.cache_key(policy),
            )
        return run()

    def _look_up_code(
        self,
        text: str,
        from_system: str,
        *,
        normalized_domain: frozenset[str] | None,
        context: ResolutionContext | None,
        deadline: float | None,
    ) -> ResolutionResult:
        return self._code_lookup.resolve(
            text,
            from_system,
            domains=normalized_domain,
            context=self._query_preparer.effective_context(context),
            deadline=deadline,
        )

    def _resolve_with_capabilities(
        self,
        text: str,
        capabilities: CapabilityStep,
        *,
        normalized_domain: frozenset[str] | None,
        context: ResolutionContext | None,
        from_system: str | None,
        deadline: float | None,
        on_detailed: Callable[[Query, PipelineResult], None] | None,
        trace_sink: TraceSink | None,
        answers: RowAnswers | None,
        call: CapabilityCall | None,
        built: ResolutionResult | None,
        policy: MatchPolicy | None,
    ) -> ResolutionResult:
        """Ask the custom capabilities, run the built-in matching and combine both."""
        from resolvekit.core.util.normalization import NormalizationError

        def match(
            domains: frozenset[str] | None, trace_sink: TraceSink | None
        ) -> PipelineResult:
            """Return what decides the row without capabilities, in some domains."""
            if built is not None and ReasonCode.SENTINEL_BLOCKED in built.reasons:
                return PipelineResult(result=built)
            if from_system is not None:
                found = self._look_up_code(
                    text,
                    from_system,
                    normalized_domain=domains,
                    context=context,
                    deadline=deadline,
                )
                return PipelineResult(result=found)
            return capabilities.match(row, domains, trace_sink, deadline=deadline)

        try:
            query, ctx = self._query_preparer.prepare_query(
                text, context, normalized_domain
            )
        except NormalizationError:
            if built is not None:
                return built
            if from_system is not None:
                return match(normalized_domain, None).result
            return self._query_preparer.invalid_query_result()

        row = (query, ctx)
        trace = trace_sink if trace_sink is not None else capabilities.trace_sink
        try:
            ask_rerankers = (
                answers is None and from_system is None and capabilities.reranks(policy)
            )
            call = call or capabilities.start()
            if answers is None:
                (answers,) = capabilities.ask(
                    [row],
                    from_system=from_system,
                    policy=policy,
                    deadline=deadline,
                    trace=trace,
                    call=call,
                )
            if policy is not None:
                answers = replace(answers, preferred=policy.preferred)
            result = _undecided(answers)
            if result is None:
                if answers.settled is not None:
                    details = PipelineResult(result=answers.settled)
                else:
                    details = capabilities.decide(
                        row,
                        answers,
                        built=built,
                        match=match,
                        deadline=deadline,
                        trace_sink=trace_sink,
                    )
                if ask_rerankers:
                    settled = capabilities.settled(row, answers, details)
                    (answers,) = capabilities.rerank(
                        [settled], policy=policy, deadline=deadline, call=call
                    )
                    result = _undecided(answers)
            if result is None:
                if answers.reranking is not None:
                    details = settle_reranking(details, answers.reranking)
                check_deadline(deadline)
                matched = built is None and from_system is None
                if on_detailed is not None and (matched or answers.answered):
                    on_detailed(query, details)
                result = details.result
        except TimeoutError:
            result = _TIMEOUT_RESULT
        except UnknownCodeSystemError:
            raise
        except Exception as error:
            # A failing store is an error result here, as in the runner.
            emit_pipeline_error(trace, error)
            result = ResolutionResult._from_error(error)
        result = result.model_copy(update={"query_text": text})
        if answers is not None and answers.settled is not None:
            answers = replace(answers, settled=None)
        result._capability_answers = answers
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


def _undecided(answers: RowAnswers) -> ResolutionResult | None:
    """Return the error of a row whose capabilities did not answer, if there is one."""
    if answers.failed is not None:
        return ResolutionResult(
            status=ResolutionStatus.ERROR, reasons=(ReasonCode.CAPABILITY_FAILED,)
        )
    if answers.unreadable is not None:
        return ResolutionResult._from_error(answers.unreadable.error)
    return None
