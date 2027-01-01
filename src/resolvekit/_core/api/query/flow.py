"""Look up one row (``ResolveFlow``).

Checks the input, decides the row or takes its decision from the cache, applies the
rules of the call, and binds what ``result.explain()`` needs to repeat the lookup.
"""

from __future__ import annotations

import math
import time
import weakref
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, Any

from resolvekit._core.api.query.context import (
    _normalize_domain,
    check_context_keys,
    coerce_context,
)
from resolvekit._core.api.query.groups import apply_group_preference_tiebreak
from resolvekit._core.catalogue.options import check_timeout
from resolvekit._core.engine.interfaces import _TIMEOUT_RESULT, PipelineResult
from resolvekit._core.engine.multi_runner import MultiPackRunner
from resolvekit._core.engine.settle import settle_reranking
from resolvekit._core.errors_base import ResolverClosedError
from resolvekit._core.explain.helpers import emit_pipeline_error
from resolvekit._core.linking.exact_code import check_deadline
from resolvekit._core.model import (
    MatchTier,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.model.query import _SpanContext
from resolvekit._core.util.lookup_input import coerce_lookup_input
from resolvekit._core.util.name_forms import (
    bare_forms,
    plain_text,
    unwrapped,
    without_closing_marks,
    without_end_stop,
)
from resolvekit._core.util.normalization import NormalizationError
from resolvekit._core.util.sentinel import DEFAULT_BLOCKLIST

if TYPE_CHECKING:
    from resolvekit._core.api.query.capabilities import CapabilityCall, CapabilityStep
    from resolvekit._core.api.query.match_policy import MatchPolicy
    from resolvekit._core.api.resolver import Resolver
    from resolvekit._core.explain import TraceSink
    from resolvekit._core.model import EntityRecord, Query
    from resolvekit._core.model.capability_answers import RowAnswers


class ResolveFlow:
    """Answers one row, from the raw input to a result that can explain itself.

    A resolver has one, for as long as it lives. The caller holds the ``Operation``
    that keeps the stores open.
    """

    def __init__(self, resolver: Resolver) -> None:
        self._resolver_ref: weakref.ref[Any] = weakref.ref(resolver)
        self._runner = resolver._runner
        self._query_preparer = resolver._query_preparer
        self._prefer_group = apply_group_preference_tiebreak
        self._code_lookup = resolver._code_lookup
        self._cache = resolver._query_cache
        self._max_query_length = resolver._max_query_length
        self._sentinel_blocklist = resolver._sentinel_blocklist
        # Any other backend knows only the public signature.
        self._runner_options: dict[str, Any] = (
            {"_is_blocked": self._sentinel_blocklist.is_blocked}
            if self._sentinel_blocklist is not None
            and isinstance(self._runner, MultiPackRunner)
            else {}
        )
        self._default_timeout = resolver._default_timeout
        # Set once, by the loader, when the selection holds custom capabilities.
        self.capabilities: CapabilityStep | None = None

    @property
    def _resolver(self) -> Resolver:
        # The resolver keeps this object, so a strong reference would be a cycle.
        resolver = self._resolver_ref()
        assert resolver is not None, "only the resolver itself uses this object"
        return resolver

    def check_options(
        self, domain: str | list[str] | None, from_system: str | None
    ) -> frozenset[str] | None:
        """Return the domains that a call names, after checking them and the system."""
        if domain is None and from_system is None:
            return None
        domains = _normalize_domain(domain)
        self._query_preparer.validate_domains(domains)
        self._code_lookup.validate_system(from_system)
        return domains

    def budget(self, timeout: float | None) -> float | None:
        """Return the seconds that a lookup has, or None without a limit."""
        effective = (
            check_timeout(timeout) if timeout is not None else self._default_timeout
        )
        # Budgets below one nanosecond have already elapsed by the time
        # a query can run. Coarse clocks may otherwise report the same tick.
        if effective is not None and effective < 1e-9:
            return 0.0
        return effective

    def deadline(self, timeout: float | None) -> float | None:
        """Return the monotonic time at which a lookup that starts now must stop."""
        budget = self.budget(timeout)
        return time.monotonic() + budget if budget is not None else None

    def is_blocked(self, text: str) -> bool:
        """Whether *text* is on the blocklist."""
        if self._sentinel_blocklist is None:
            return False
        plain = plain_text(text)
        forms = {text, plain, without_end_stop(plain)}
        if any(map(self._sentinel_blocklist.is_blocked, forms)):
            return True
        # Codes and names such as "-999" and "The Others" can be in the caller's data, so
        # only the caller's own entries also cover a text with marks around it.
        # Finding the marks is slow in a long text.
        if (
            self._sentinel_blocklist == DEFAULT_BLOCKLIST
            or len(text) > self._max_query_length
        ):
            return False
        return any(
            self._sentinel_blocklist.is_blocked(form)
            and not DEFAULT_BLOCKLIST.is_blocked(form)
            for form in bare_forms(text)
        )

    def own_names(
        self, text: str, domains: frozenset[str] | None = None
    ) -> frozenset[tuple[str | None, str]]:
        """Return the caller's records that have a blocklisted text as their name.

        Each comes with its domain. Other texts, and names that differ in more than
        capitals and outer spaces, give nothing. Neither do texts that the caller put
        on the blocklist, nor aliases, whose column can hold "n/a" for a missing value.
        """
        if not isinstance(self._runner, MultiPackRunner) or not self.is_blocked(text):
            return frozenset()
        forms = {
            form.strip().casefold()
            for form in (text, without_end_stop(plain_text(text)))
        }
        if not any(map(DEFAULT_BLOCKLIST.is_blocked, forms)):
            return frozenset()
        found = set()
        for domain in domains or self._runner.available_packs:
            store = self._runner.store_for_domain(domain)
            for form in forms:
                try:
                    key = self._resolver._name_key(form, domain)
                except NormalizationError:
                    continue
                for entity_id in store.lookup_user_name_exact(key, {"canonical"}):
                    record = store.get_entity(entity_id)
                    if (
                        record is not None
                        and record.canonical_name.strip().casefold() in forms
                    ):
                        found.add((domain, entity_id))
        return frozenset(found)

    def names_nothing(self, text: str, domains: frozenset[str] | None = None) -> bool:
        """Whether *text* is on the blocklist and no record of the caller has it."""
        return self.is_blocked(text) and not self.own_names(text, domains)

    def matching_options(
        self, text: str, domains: frozenset[str] | None
    ) -> dict[str, Any]:
        """Return the options of the runner for a text."""
        if own := self.own_names(text, domains):
            # Bundled agencies are called "Other" too.
            return {"_allowed": own}
        return self._runner_options

    def uses_context(self, text: str, from_system: str | None) -> bool:
        """Whether the context can change the result for a text or a code."""
        step = self.capabilities
        return (
            from_system is not None
            or (step is not None and step.overrides)
            or not self.names_nothing(text)
        )

    def resolve_input(
        self,
        text: object,
        *,
        domain: str | list[str] | None,
        context: ResolutionContext | dict[str, Any] | None,
        from_system: str | None,
        include_entity: bool,
        timeout: float | None,
        on_context: Callable[[ResolutionContext], None] | None = None,
        id_only: bool = False,
        on_detailed: Callable[[Query, PipelineResult], None] | None = None,
        trace_sink: TraceSink | None = None,
        policy: MatchPolicy | None = None,
        capability_answers: RowAnswers | None = None,
        capability_call: CapabilityCall | None = None,
    ) -> ResolutionResult:
        """Check the input and options of a single lookup, and resolve it.

        *on_context* receives the context in effect. *on_detailed* receives the query
        and all candidates, and makes unsupported input a result instead of an error.
        """
        resolver = self._resolver
        domains = self.check_options(domain, from_system)
        check_context_keys(context, resolver=resolver, domains=domains)
        # result.explain() replays with an infinite budget, which also
        # overrides the default timeout. Other calls need a finite one.
        budget = (
            None
            if trace_sink is not None and timeout == math.inf
            else self.budget(timeout)
        )
        deadline = time.monotonic() + budget if budget is not None else None
        try:
            value = coerce_lookup_input(text)
            reason = ReasonCode.INVALID_QUERY
        except TypeError:
            if on_detailed is None:
                raise
            value = None
            reason = ReasonCode.INVALID_INPUT_TYPE
        if value is None:
            return self._query_preparer.invalid_query_result(reason)._bind_explanation(
                self._resolver_ref, source="invalid_input"
            )
        try:
            typed_context = coerce_context(
                context, resolver=resolver, domains=domains, deadline=deadline
            )
            check_deadline(deadline)
        except TimeoutError:
            result = _TIMEOUT_RESULT.model_copy(update={"query_text": value})
            return result._bind_explanation(self._resolver_ref, source="timeout")
        if on_context is not None:
            on_context(self._query_preparer.effective_context(typed_context))
        if self.uses_context(value, from_system):
            resolver._context_checks.warn(typed_context, value, deadline=deadline)
        return self.resolve_row(
            value,
            normalized_domain=domains,
            context=typed_context,
            include_entity=include_entity,
            timeout=budget,
            from_system=from_system,
            id_only=id_only,
            deadline=deadline,
            on_detailed=on_detailed,
            trace_sink=trace_sink,
            policy=policy,
            capability_answers=capability_answers,
            capability_call=capability_call,
            closing_marks=True,
        )

    def resolve_label(
        self,
        text: str,
        *,
        context: ResolutionContext | None = None,
        normalized_domain: frozenset[str] | None = None,
        deadline: float | None = None,
    ) -> ResolutionResult:
        """Resolve a name that a call needs besides its own text.

        Labels are not the text that a caller resolves, so capabilities are not asked,
        and a blocklisted label names nothing, even if a record of the caller has it.
        """
        value = coerce_lookup_input(text)
        if value is None:
            return self._query_preparer.invalid_query_result()
        if self.is_blocked(value):
            return self._blocked_result(value, normalized_domain, context)
        return self.resolve_row(
            value,
            normalized_domain=normalized_domain,
            context=context,
            # A deadline overrides the default timeout. An infinite one means no limit.
            timeout=self.budget(None) if deadline is None else None,
            deadline=None if deadline == math.inf else deadline,
            use_capabilities=False,
        )

    def _blocked_result(
        self,
        text: str,
        normalized_domain: frozenset[str] | None,
        context: ResolutionContext | None,
    ) -> ResolutionResult:
        return ResolutionResult(
            status=ResolutionStatus.NO_MATCH,
            reasons=(ReasonCode.SENTINEL_BLOCKED,),
            query_text=text,
        )._bind_explanation(
            self._resolver_ref,
            domain=normalized_domain,
            context=context,
            source="sentinel_blocklist",
        )

    def resolve_row(
        self,
        text: str,
        *,
        normalized_domain: frozenset[str] | None = None,
        context: ResolutionContext | None = None,
        include_entity: bool = False,
        timeout: float | None = None,
        from_system: str | None = None,
        records: dict[tuple[str | None, str], EntityRecord | None] | None = None,
        id_only: bool = False,
        deadline: float | None = None,
        on_detailed: Callable[[Query, PipelineResult], None] | None = None,
        trace_sink: TraceSink | None = None,
        policy: MatchPolicy | None = None,
        use_capabilities: bool = True,
        capability_answers: RowAnswers | None = None,
        capability_call: CapabilityCall | None = None,
        built: ResolutionResult | None = None,
        closing_marks: bool = False,
    ) -> ResolutionResult:
        """Execute one validated row and bind provenance to the returned decision.

        With *closing_marks*, a row without a match by name is also read without the
        marks at its end, as :meth:`_named_without_marks` says.
        """
        ref = self._resolver_ref
        if not isinstance(text, str):
            return (
                self._query_preparer.invalid_query_result(ReasonCode.INVALID_INPUT_TYPE)
                .model_copy()
                ._bind_explanation(ref, source="invalid_input")
            )
        if deadline is None and timeout is not None:
            deadline = time.monotonic() + timeout
        try:
            check_deadline(deadline)
        except TimeoutError:
            return _TIMEOUT_RESULT.model_copy(
                update={"query_text": text}
            )._bind_explanation(ref, source="timeout")
        if not text.strip():
            return (
                self._query_preparer.invalid_query_result()
                .model_copy(update={"query_text": text})
                ._bind_explanation(
                    ref,
                    domain=normalized_domain,
                    context=context,
                    source="invalid_input",
                )
            )
        # In running text "None" and "Other" are ordinary words, so parse() blocks them
        # even if the caller has a record with that name.
        blocks = from_system is None and (
            self.is_blocked(text)
            if isinstance(context, _SpanContext)
            else self.names_nothing(text, normalized_domain)
        )
        if blocks:
            blocked = self._blocked_result(text, normalized_domain, context)
            step = self.capabilities if use_capabilities else None
            if step is None or not step.overrides:
                return blocked
            built = blocked

        result = self.decide(
            text,
            normalized_domain=normalized_domain,
            context=context,
            from_system=from_system,
            deadline=deadline,
            on_detailed=on_detailed,
            trace_sink=trace_sink,
            id_only=id_only,
            use_capabilities=use_capabilities,
            capability_answers=capability_answers,
            capability_call=capability_call,
            built=built,
            policy=policy,
        )
        if (
            closing_marks
            and from_system is None
            and result.status is not ResolutionStatus.ERROR
            and not _is_named(result)
        ):
            # This comes before the policy, because explain() repeats the decision
            # without it.
            result = self._named_without_marks(
                text,
                result,
                normalized_domain=normalized_domain,
                context=context,
                deadline=deadline,
                on_detailed=on_detailed,
                trace_sink=trace_sink,
            )
        # The cache holds the decision itself, so each call applies its own rules.
        decision = result
        if policy is not None:
            result = policy.apply(decision, get_entity=self._code_lookup.get_entity)
        changed = result is not decision
        if result.is_ambiguous and context is not None:
            result = self._without_foreign(result, context)
        try:
            # The decision stands if it finished inside the budget. Hydration is
            # a point read, so time it spends past the deadline is not a timeout.
            check_deadline(deadline)
            if (
                include_entity
                and result.entity_id
                and result.is_resolved
                and result.entity is None
            ):
                result = self.hydrate(result, records)
        except TimeoutError:
            # Such a decision may say what took the time.
            if ReasonCode.TIMEOUT not in result.reasons:
                result = _TIMEOUT_RESULT.model_copy(update={"query_text": text})
                changed = False
        settled = result
        result = settled._unless_undecided()
        changed |= result is not settled
        source = None
        if result.query_text is None:
            result = result.model_copy(update={"query_text": text})
            source = "invalid_input"
        elif result.status is ResolutionStatus.ERROR:
            source = "timeout" if ReasonCode.TIMEOUT in result.reasons else "row_error"
        elif from_system is not None:
            source = f"code.{from_system}"
        elif ReasonCode.SENTINEL_BLOCKED in result.reasons:
            source = "sentinel_blocklist"
        if changed:
            result._raw_decision = decision._bind_explanation(
                ref,
                domain=normalized_domain,
                context=context,
                from_system=from_system,
                source=source,
            )
        if (id_only and result.is_resolved) or (
            source is None and normalized_domain is None and context is None
        ):
            result._explainer = ref
            return result
        return result._bind_explanation(
            ref,
            domain=normalized_domain,
            context=context,
            from_system=from_system,
            source=source,
        )

    def _named_without_marks(
        self,
        text: str,
        found: ResolutionResult,
        *,
        normalized_domain: frozenset[str] | None,
        context: ResolutionContext | None,
        deadline: float | None,
        on_detailed: Callable[[Query, PipelineResult], None] | None,
        trace_sink: TraceSink | None,
    ) -> ResolutionResult:
        """Return the match by name of *text* without the marks at its end, or *found*.

        "Egypt*" is Egypt, "Republic of Slovakia (a)" is Slovakia, and "Cummins (1)" is
        Cummins Inc. A code does not count, because "CO²" is not Colombia. *found* is the
        result of the whole text.
        A name that several records share counts, so "Congo (the) *" is as ambiguous
        as "Congo (the)". A mark can tell the caller's own records apart, so none of
        them may be a candidate. An answer of a custom capability for the text as
        written stands. Only capabilities that override stored names, as corrections do,
        are asked about the rest of the text.
        """
        if len(text) > self._max_query_length:
            return found
        plain, runner = without_closing_marks(text), self._runner
        answers = found._capability_answers
        if (
            plain in {"", unwrapped(text)}
            or (answers is not None and not answers.decide_nothing)
            or not isinstance(runner, MultiPackRunner)
            or self.is_blocked(plain)
            or self._lists_own_record(runner, found)
        ):
            return found
        decide = partial(
            self.decide,
            normalized_domain=normalized_domain,
            context=context,
            from_system=None,
            deadline=deadline,
        )
        if self.capabilities is not None:
            try:
                overriding = self.capabilities.overriding_answer(
                    plain, context, normalized_domain, deadline
                )
            except TimeoutError:
                return found
            if overriding is not None:
                return decide(
                    text,
                    capability_answers=overriding,
                    on_detailed=on_detailed,
                    trace_sink=trace_sink,
                )
        decide = partial(decide, plain, use_capabilities=False)
        result = decide()
        if not (
            _is_named(result)
            or _is_shared_name(result)
            or (found.status is ResolutionStatus.NO_MATCH and _is_short_name(result))
        ) or self._lists_own_record(runner, result):
            return found
        if on_detailed is not None:

            def collect(query: Query, details: PipelineResult) -> None:
                query._typed = text
                on_detailed(query, details)

            decide(on_detailed=collect, trace_sink=trace_sink)
        result = result.model_copy(update={"query_text": text})
        result._capability_answers = answers
        return result

    def _without_foreign(
        self, result: ResolutionResult, context: ResolutionContext
    ) -> ResolutionResult:
        """Keep ``on_ambiguous="best"`` from agencies and parties of other countries.

        Rerankers can add candidates, so this comes after them.
        """
        runner = self._runner
        named = context.country or any(
            parent.startswith("country/") for parent in context.parent_ids or ()
        )
        if not named or not isinstance(runner, MultiPackRunner):
            return result
        guess = result.best_candidate
        foreign = {
            c.entity_id
            for c in (*result.candidates, *([guess] if guess is not None else []))
            if (pack_id := c.pack_id or result.pack_id) is not None
            and runner._is_foreign(pack_id, c.entity_id, context)
        }
        if not foreign:
            return result
        # The cache holds the result that came in.
        result = result.model_copy()
        result._disputed_ids |= foreign
        return result

    @staticmethod
    def _lists_own_record(runner: MultiPackRunner, result: ResolutionResult) -> bool:
        return any(
            runner._is_own_record(pack_id, candidate.entity_id)
            for candidate in result.candidates
            if (pack_id := candidate.pack_id or result.pack_id) is not None
        )

    def hydrate(
        self,
        result: ResolutionResult,
        records: dict[tuple[str | None, str], EntityRecord | None] | None,
    ) -> ResolutionResult:
        """Read each pack-qualified record once per batch, isolating alias rows."""
        assert result.entity_id is not None
        key = (result.pack_id, result.entity_id)
        if records is not None and key in records:
            saved = records[key]
            entity = saved._detached() if saved is not None else None
        else:
            entity = self._code_lookup.get_entity(*key)
            if records is not None:
                records[key] = entity
        return (
            result.model_copy(update={"entity": entity})
            if entity is not None
            else result
        )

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
        effective = self._query_preparer.effective_context(context)

        def look_up(code: str) -> ResolutionResult:
            return self._code_lookup.resolve(
                code,
                from_system,
                domains=normalized_domain,
                context=effective,
                deadline=deadline,
            )

        result = look_up(text)
        plain = plain_text(text)
        for form in dict.fromkeys((plain, without_end_stop(plain))):
            if result.status is not ResolutionStatus.NO_MATCH or form in {"", text}:
                continue
            result = look_up(form).model_copy(update={"query_text": text})
        return result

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
                    context=ctx,
                    deadline=deadline,
                )
                return PipelineResult(result=found)
            return capabilities.match(row, domains, trace_sink, deadline=deadline)

        ctx = self._query_preparer.effective_context(context)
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
                answers = capabilities.with_failure(
                    answers, details.result, ctx, policy
                )
                result = _undecided(answers)
                if result is None and ask_rerankers:
                    settled = capabilities.settled(row, answers, details)
                    (answers,) = capabilities.rerank(
                        [settled], policy=policy, deadline=deadline, call=call
                    )
                    result = _undecided(answers)
            if result is None:
                if answers.reranking is not None:
                    details = settle_reranking(details, answers.reranking)
                    answers = capabilities.with_failure(
                        answers, details.result, ctx, policy
                    )
                    result = _undecided(answers)
                check_deadline(deadline)
            if result is None:
                matched = built is None and from_system is None
                if on_detailed is not None and (matched or answers.answered):
                    on_detailed(query, details)
                result = details.result
        except TimeoutError:
            result = _TIMEOUT_RESULT
            if call is not None and call.ran_late is not None:
                result = result.model_copy()
                result._applied_rules = (call.ran_late,)
        except ResolverClosedError:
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
        try:
            query, ctx = self._query_preparer.prepare_query(
                text, context, normalized_domain
            )
        except NormalizationError:
            return self._query_preparer.invalid_query_result()

        options = self.matching_options(text, normalized_domain)
        if on_detailed is None and "_allowed" not in options:
            result = self._runner.resolve(query, ctx, deadline=deadline, **options)
        else:
            details = self._runner.resolve_detailed(
                query,
                ctx,
                deadline=deadline,
                trace_sink=trace_sink,
                **options,
            )
            if on_detailed is not None:
                on_detailed(query, details)
            result = details.result
        return self._prefer_group(result.model_copy(update={"query_text": text}))


def _is_named(result: ResolutionResult) -> bool:
    """Whether the match has the text as a name, or after a phrase before its name."""
    if not result.is_resolved or result.is_spelling_correction:
        return False
    return result.match_tier is MatchTier.EXACT_NAME or any(
        evidence.matched_field == "name"
        for candidate in result.candidates
        if candidate.entity_id == result.entity_id
        for evidence in candidate.top_evidence
    )


def _is_short_name(result: ResolutionResult) -> bool:
    """Whether the text has enough of a stored name, as "Cummins" of Cummins Inc."""
    return (
        result.is_resolved
        and result.match_tier is MatchTier.FTS
        and not result.is_spelling_correction
    )


def _is_shared_name(result: ResolutionResult) -> bool:
    """Whether several records have the text as a name."""
    return result.is_ambiguous and result.match_tier is MatchTier.EXACT_NAME


def _undecided(answers: RowAnswers) -> ResolutionResult | None:
    """Return the error of a row whose capabilities did not answer, if there is one."""
    if answers.failed is not None:
        result = ResolutionResult(
            status=ResolutionStatus.ERROR, reasons=(ReasonCode.CAPABILITY_FAILED,)
        )
        result._cause = answers.cause
        return result
    if answers.unreadable is not None:
        return ResolutionResult._from_error(answers.unreadable.error)
    return None
