"""Observe and grade the resolver's normal scalar decision path."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from resolvekit.core.api.output_spec import UNSET, apply_resolved_output
from resolvekit.core.model import ReasonCode, ResolutionStatus
from resolvekit.core.util.lookup_input import coerce_lookup_input
from resolvekit.evals._cases import Ambiguous, Case, Expectation, Resolved
from resolvekit.evals._report import Observation, Row, Status
from resolvekit.evals._values import capture

if TYPE_CHECKING:
    from resolvekit import Resolver
    from resolvekit.core.model import ResolutionContext, ResolutionResult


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


def _observe(resolver: Resolver, case: Case) -> Observation:
    from resolvekit import Resolver

    if getattr(resolver.resolve, "__func__", None) is not Resolver.resolve:
        raise ValueError(
            "scalar evaluation requires the standard Resolver.resolve dispatch"
        )
    projection = case.to is not None or case._projection is not None
    effective_context: list[ResolutionContext] = []
    raw_input = case.input
    try:
        # This is the same validated raw call used by Resolver.resolve(). It
        # retains the entire literal tie before the public wrapper raises.
        result = resolver._resolve_input(
            raw_input,
            domain=list(case.domain) if isinstance(case.domain, tuple) else case.domain,
            context=case.context,
            from_system=case.from_system,
            include_entity=projection,
            timeout=case.timeout,
            on_context=effective_context.append,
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
    observed = Observation(
        status=status,
        identity=winner,
        candidates=candidates,
        candidates_complete=complete,
        candidate_order=order,
        confidence=result.confidence,
        reasons=result.reasons,
        effective_context_evidence=context,
        pack_failures=result._pack_failures,
    )
    if projection and status is not Status.ERROR:
        return _observe_projection(resolver, case, result, raw_input, observed)
    return observed


def _observe_projection(
    resolver: Resolver,
    case: Case,
    result: ResolutionResult,
    raw_input: object,
    observed: Observation,
) -> Observation:
    spec = resolver._output_spec if case.to is None else None
    if case.to is None and spec is None:
        return observed.model_copy(
            update={"projection_issue": "no default projection is configured"}
        )
    if raw_input is None:
        return observed.model_copy(
            update={"projection_issue": "a null input returned a raw decision"}
        )
    if observed.status is Status.AMBIGUOUS:
        return observed.model_copy(
            update={
                "projection_issue": "the lookup raised an ambiguity before projection"
            }
        )
    try:
        value = apply_resolved_output(result, to=case.to or UNSET, spec=spec)
        return observed.model_copy(update={"projection_evidence": capture(value)})
    except Exception as exc:
        return observed.model_copy(
            update={
                "projection_issue": "the requested projection raised an error",
                "error_detail": f"{type(exc).__name__}: {exc}",
            }
        )


def _describe(value: Resolved | None) -> str:
    return f"{value.pack_id}:{value.entity_id}" if value else "unqualified entity"


def grade_observation(  # noqa: PLR0911
    expected: Expectation, observed: Observation, projection: str | None
) -> tuple[bool | None, str]:
    if observed.status is Status.ERROR:
        return None, "resolution error"
    if ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in observed.reasons:
        return None, "exact-match evidence is incomplete"
    if observed.pack_failures and observed.status is Status.NO_MATCH:
        return None, "pack failure prevents verification of a genuine abstention"
    if expected.kind != observed.status.value:
        received = (
            _describe(observed.identity)
            if observed.status is Status.RESOLVED
            else observed.status.value
        )
        wanted = (
            _describe(expected) if isinstance(expected, Resolved) else expected.kind
        )
        return False, f"expected {wanted}. Observed {received}"
    if isinstance(expected, Resolved):
        if observed.identity is None:
            return None, "resolved identity lacks pack qualification"
        if expected != observed.identity:
            return (
                False,
                f"expected {_describe(expected)}. Observed {_describe(observed.identity)}",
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
                f"expected ambiguity including {', '.join(sorted(map(_describe, missing)))}. Required candidates were absent",
            )
    if projection is not None:
        if observed.projection_evidence is None:
            return None, "required projection is unavailable"
        if projection != observed.projection_evidence:
            return False, "expected projection differs from observed projection"
    return True, "expectation satisfied"


def evaluate_case(
    resolver: Resolver,
    case: Case,
    expected: Expectation,
    entity_exists: Callable[[Resolved], bool],
) -> Row:
    try:
        observed = _observe(resolver, case)
    except Exception as exc:
        observed = Observation(
            status=Status.ERROR, error_detail=f"{type(exc).__name__}: {exc}"
        )
    issues = []
    if observed.status is Status.ERROR:
        issues.append(
            "resolution error"
            + (f" ({', '.join(observed.reasons)})" if observed.reasons else "")
        )
    issues.extend(
        f"pack {pack!r} failed ({', '.join(reasons) or 'unspecified'})"
        for pack, reasons in observed.pack_failures
    )
    if observed.projection_issue is not None:
        issues.append(observed.projection_issue)
    gold = (
        (expected,)
        if isinstance(expected, Resolved)
        else expected.includes
        if isinstance(expected, Ambiguous)
        else ()
    )
    for item in gold:
        try:
            if not entity_exists(item):
                issues.append(
                    f"gold entity {_describe(item)} is absent from the catalogue"
                )
        except Exception:
            issues.append(f"could not verify gold entity {_describe(item)}")
    passed, reason = grade_observation(expected, observed, case._projection)
    if passed is None and reason not in issues:
        issues.append(reason)
    return Row(
        case_id=case.id,
        expected=expected,
        observed=observed,
        passed=passed,
        reason=reason,
        issues=tuple(issues),
        input_evidence=case._input,
        request_evidence=capture(case._request()),
        supplied_context_evidence=case._context,
        tags_evidence=case._tags,
        expected_projection_evidence=case._projection,
    )
