"""Observe and grade the resolver's normal scalar decision path."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from resolvekit._core.errors import AmbiguousResolutionError, OutputMissingError
from resolvekit._core.model import ReasonCode, ResolutionStatus
from resolvekit._core.util.lookup_input import coerce_lookup_input
from resolvekit.evals._execution.capabilities import AskedCapabilities
from resolvekit.evals._execution.collections import (
    absent_issue,
    describe,
    gold_entities,
    grade_parse,
    grade_suggest,
    parse_observation,
    suggest_observation,
)
from resolvekit.evals._execution.custom import EvaluationCase
from resolvekit.evals._inputs.collections import (
    ParseCase,
    ParseExpectation,
    SuggestExpectation,
)
from resolvekit.evals._inputs.resolution import Ambiguous, Case, Expectation, Resolved
from resolvekit.evals._inputs.values import capture
from resolvekit.evals._results.report import Label, Observation, Row, Status

if TYPE_CHECKING:
    from resolvekit import Resolver
    from resolvekit._core.model import ResolutionContext, ResolutionResult


def _status(result: ResolutionResult) -> Status:
    if result.status is ResolutionStatus.NO_MATCH:
        reasons = result.reasons
        if ReasonCode.SENTINEL_BLOCKED in reasons:
            return Status.BLOCKED
        if (
            ReasonCode.INVALID_INPUT_TYPE in reasons
            or ReasonCode.INVALID_QUERY in reasons
        ):
            return Status.INVALID_INPUT
    return Status(result.status.value)


def _observe(resolver: Resolver, case: Case, asked: AskedCapabilities) -> Observation:
    projection = case.to is not None or case._projection is not None
    effective_context: list[ResolutionContext] = []
    raw_input = case.input
    try:
        # Resolver.resolve() makes the same call. It returns the whole literal tie
        # that the public wrapper would raise on.
        result = resolver._resolve_input(
            raw_input,
            domain=case._call_domain,
            context=case.context,
            from_system=case.from_system,
            include_entity=projection,
            timeout=case.timeout,
            on_context=effective_context.append,
            capability_answers=asked.unreadable.get(case.id),
            capability_call=asked.call(case),
            **resolver._match_rules(case.min_tier, case.prefer_types),
        )
    except TypeError:
        # Only a genuine invalid query type may satisfy InvalidInput().
        try:
            coerce_lookup_input(raw_input)
        except TypeError as exc:
            return Observation(
                status=Status.INVALID_INPUT,
                reasons=(ReasonCode.INVALID_INPUT_TYPE,),
                error_detail=str(exc),
                projection_issue="invalid input raised before projection"
                if projection
                else None,
            )
        raise

    status = _status(result)
    winner = None
    if (
        status is Status.RESOLVED
        and result.pack_id is not None
        and result.entity_id is not None
    ):
        winner = Resolved(pack_id=result.pack_id, entity_id=result.entity_id)

    full_tie = result._explicit_candidates
    summaries = full_tie or result.candidates
    candidates = tuple(
        Resolved(pack_id=item.pack_id, entity_id=item.entity_id)
        for item in summaries
        if item.pack_id is not None
    )
    complete = bool(full_tie) or (
        result._candidate_preview_complete and len(candidates) == len(summaries)
    )
    order = None
    if candidates:
        if full_tie:
            order = "unranked"
        elif ReasonCode.AMBIGUOUS_DOMAIN_COLLISION in result.reasons:
            order = "interleaved"
        else:
            order = "ranked"
    context = capture(effective_context[0].model_dump()) if effective_context else None
    probability = None
    if (
        winner is not None
        and result.score is not None
        and (winner.pack_id, winner.entity_id, result.score)
        in result._calibrated_scores
    ):
        probability = result.score
    observed = Observation(
        status=status,
        identity=winner,
        candidates=candidates,
        candidates_complete=complete,
        candidate_order=order,
        score=result.score,
        verified_probability=probability,
        reasons=result.reasons,
        effective_context_evidence=context,
        pack_failures=result._pack_failures,
        capabilities=asked.used_by(case),
        error_detail=_error_detail(result),
    )
    if projection and status is not Status.ERROR:
        return _observe_projection(resolver, case, result, observed)
    return observed


def _error_detail(result: ResolutionResult) -> str | None:
    """Say what failed in an error result, or None if that is unknown."""
    if _status(result) is not Status.ERROR:
        return None
    parts = []
    answers = result._capability_answers
    if answers is not None and answers.failed is not None:
        parts.append(f"the capability {answers.failed!r} failed ({answers.failure})")
    if result._cause is not None:
        error = result._cause.error
        parts.append(f"{type(error).__name__}: {error}")
    return ": ".join(parts) or None


def _observe_projection(
    resolver: Resolver,
    case: Case,
    result: ResolutionResult,
    observed: Observation,
) -> Observation:
    if case.to is None:
        return observed.model_copy(
            update={"projection_issue": "the case has no to= to give a projection"}
        )
    try:
        target = resolver._output_target(case.to)
        value = resolver._resolve_output(result, target)
        return observed.model_copy(update={"projection_evidence": capture(value)})
    except OutputMissingError:
        return observed.model_copy(update={"projection_evidence": capture(None)})
    except AmbiguousResolutionError:
        return observed.model_copy(
            update={
                "projection_issue": "the lookup raised an ambiguity before projection"
            }
        )
    except Exception as exc:
        return observed.model_copy(
            update={
                "projection_issue": "the requested projection raised an error",
                "error_detail": f"{type(exc).__name__}: {exc}",
            }
        )


def _grade(  # noqa: PLR0911
    expected: Expectation, observed: Observation, projection: str | None
) -> tuple[bool | None, str]:
    if expected.kind != observed.status.value:
        received = (
            describe(observed.identity)
            if observed.status is Status.RESOLVED
            else observed.status.value
        )
        wanted = describe(expected) if isinstance(expected, Resolved) else expected.kind
        return False, f"expected {wanted}. Observed {received}"
    if isinstance(expected, Resolved):
        if observed.identity is None:
            return None, "resolved identity lacks pack qualification"
        if expected != observed.identity:
            return (
                False,
                f"expected {describe(expected)}. Observed {describe(observed.identity)}",
            )
    if isinstance(expected, Ambiguous):
        missing = set(expected.includes).difference(observed.candidates)
        if missing:
            if not observed.candidates_complete:
                return (
                    None,
                    "candidate preview cannot establish required ambiguity membership",
                )
            return (
                False,
                f"expected ambiguity including {', '.join(sorted(map(describe, missing)))}. Required candidates were absent",
            )
    if projection is not None:
        if observed.projection_evidence is None:
            return None, "required projection is unavailable"
        if projection != observed.projection_evidence:
            return False, "expected projection differs from observed projection"
    return True, "expectation satisfied"


def _require_standard(resolver: Resolver, operation: str) -> None:
    """Private observation paths implement the standard public dispatch only."""
    from resolvekit import Resolver

    method = getattr(resolver, operation)
    if getattr(method, "__func__", None) is not getattr(Resolver, operation):
        raise ValueError(
            f"evaluation requires the standard Resolver.{operation} dispatch"
        )


def _collect(
    resolver: Resolver, case: EvaluationCase, asked: AskedCapabilities
) -> Observation:
    if isinstance(case, Case):
        _require_standard(resolver, "resolve")
        return _observe(resolver, case, asked)
    if isinstance(case, ParseCase):
        _require_standard(resolver, "parse")
        return parse_observation(resolver, case, asked)
    _require_standard(resolver, "suggest")
    return suggest_observation(resolver, case)


def grade_observation(
    expected: Label, observed: Observation, projection: str | None
) -> tuple[bool | None, str]:
    if observed.status is Status.ERROR:
        cause = f": {observed.error_detail}" if observed.error_detail else ""
        return None, f"resolution error{cause}"
    if observed.pack_failures and observed.status is Status.NO_MATCH:
        return None, "pack failure prevents verification of a genuine abstention"
    if ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in observed.reasons:
        return None, "exact-match evidence is incomplete"
    if isinstance(expected, ParseExpectation):
        return grade_parse(expected, observed)
    if isinstance(expected, SuggestExpectation):
        return grade_suggest(expected, observed)
    return _grade(expected, observed, projection)


def evaluate_case(
    resolver: Resolver,
    case: EvaluationCase,
    expected: Label,
    entity_exists: Callable[[Resolved], bool],
    asked: AskedCapabilities,
) -> Row:
    try:
        observed = _collect(resolver, case, asked)
    except Exception as exc:
        observed = Observation(
            status=Status.ERROR, error_detail=f"{type(exc).__name__}: {exc}"
        )
    issues = []
    issues.extend(
        f"pack {pack!r} failed ({', '.join(reasons) or 'unspecified'})"
        for pack, reasons in observed.pack_failures
    )
    if observed.projection_issue is not None:
        issues.append(observed.projection_issue)
    for item in gold_entities(expected):
        try:
            if not entity_exists(item):
                issues.append(absent_issue(item))
        except Exception:
            issues.append(f"could not verify gold entity {describe(item)}")
    passed, reason = grade_observation(expected, observed, case._projection)
    if passed is None and reason not in issues:
        reasons = f" ({', '.join(observed.reasons)})" if observed.reasons else ""
        issues.append(reason + reasons)
    return Row(
        case_id=case.id,
        expected=expected,
        observed=observed,
        passed=passed,
        reason=reason,
        issues=tuple(issues),
        input_evidence=case._input,
        request_evidence=case._request_evidence,
        supplied_context_evidence=case._context,
        tags_evidence=case._tags,
        expected_projection_evidence=case._projection,
    )
