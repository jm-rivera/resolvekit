"""Resolve a caller-declared code system without name inference."""

from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from typing import TYPE_CHECKING

from resolvekit._core.engine.interfaces import _TIMEOUT_RESULT
from resolvekit._core.engine.settle import Owner
from resolvekit._core.engine.validity import ruled_out_by_date
from resolvekit._core.errors import (
    AmbiguousResolutionError,
    UnknownCodeSystemError,
    _ambiguous_error,
)
from resolvekit._core.explain.helpers import filter_rules
from resolvekit._core.explain.sink import MemoryTraceSink
from resolvekit._core.linking.exact_code import check_deadline, lookup_exact_code
from resolvekit._core.linking.record_links import drop_shared_codes
from resolvekit._core.model import (
    CandidateSummary,
    EntityRecord,
    MatchTier,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.module_registry import modules_with_code_system

if TYPE_CHECKING:
    from resolvekit._core.engine.interfaces import ResolverBackend
    from resolvekit._core.explain import TraceSink


def code_collision_error(
    candidates: Sequence[CandidateSummary],
) -> AmbiguousResolutionError:
    return AmbiguousResolutionError(
        candidates=candidates,
        hint="This exact code has no ranked winner. Narrow the domain or context, or select an entity ID explicitly.",
    )


def select_ambiguous_candidate(
    result: ResolutionResult, policy: str
) -> CandidateSummary | None:
    """Apply a validated ambiguity policy to an ambiguous decision.

    Returns None for ``"null"``, and for ``"best"`` if nothing speaks for a candidate.
    """
    if policy == "null":
        return None
    if result._explicit_candidates:
        raise code_collision_error(result._explicit_candidates)
    if ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons:
        raise AmbiguousResolutionError(
            candidates=result.candidates,
            hint="Exact-match evidence is incomplete. Refine the query or select an entity ID explicitly.",
        )
    if policy == "raise":
        raise _ambiguous_error(result)
    guess = result.best_candidate
    if guess is None or guess.entity_id not in result._disputed_ids:
        return guess
    # A weaker match is no replacement: it was never a rival of the one left out.
    return next(
        (
            c
            for c in result.candidates
            if c.entity_id not in result._disputed_ids
            and c.match_tier is guess.match_tier
        ),
        None,
    )


class CodeLookup:
    """Interpret one exact code across the participating pack stores."""

    def __init__(self, *, runner: ResolverBackend) -> None:
        self._runner = runner

    def validate_system(self, system: str | None) -> None:
        if system is None:
            return
        systems = self._runner.available_code_systems
        if system not in systems:
            modules = modules_with_code_system(system)
            hint = (
                f"it is in the module {' and '.join(map(repr, modules))}. Name the "
                "module in Resolver.from_modules() to load it"
                if modules
                else None
            )
            raise UnknownCodeSystemError(system, sorted(systems), hint=hint)

    def _matches(
        self,
        system: str,
        value: str,
        context: ResolutionContext,
        *,
        domains: frozenset[str] | None,
        deadline: float | None,
        trace: TraceSink | None = None,
    ) -> tuple[list[tuple[str | None, str]], bool]:
        matches, filtered = self._all_matches(
            system,
            value,
            context,
            domains=domains,
            deadline=deadline,
            trace=trace,
        )
        if len(matches) > 1:
            entities = {}
            for pack_id, entity_id in matches:
                check_deadline(deadline)
                if (entity := self.get_entity(pack_id, entity_id)) is not None:
                    entities[entity_id] = entity
            kept = set(drop_shared_codes(system, (eid for _, eid in matches), entities))
            matches = [match for match in matches if match[1] in kept]
        return matches, filtered

    def _all_matches(
        self,
        system: str,
        value: str,
        context: ResolutionContext,
        *,
        domains: frozenset[str] | None,
        deadline: float | None,
        trace: TraceSink | None = None,
    ) -> tuple[list[tuple[str | None, str]], bool]:
        from resolvekit._core.engine.multi_runner import MultiPackRunner

        runner = self._runner
        if isinstance(runner, MultiPackRunner):
            return runner._exact_code_matches(
                system,
                value,
                context,
                pack_filter=domains,
                deadline=deadline,
                trace=trace,
            )

        # A caller-supplied backend can expose pack-attributed literal lookup
        # through the existing protocol without adopting the staged runner.
        packs = sorted(
            runner.available_packs
            if domains is None
            else domains & runner.available_packs
        )
        # A stored short CIK takes precedence in every pack. The padded fallback
        # runs only when no pack holds the key as given.
        for pad in (False, True) if system == "sec:cik" else (True,):
            matches: dict[str, tuple[str | None, str]] = {}
            for pack in packs or [None]:
                scope = frozenset({pack}) if pack is not None else domains
                _, ids = lookup_exact_code(
                    system,
                    value,
                    normalize=partial(runner.normalize_code_value, pack_filter=scope),
                    lookup=partial(runner.lookup_code, pack_filter=scope),
                    deadline=deadline,
                    pad=pad,
                )
                for entity_id in ids:
                    matches.setdefault(entity_id, (pack, entity_id))
            if matches:
                break
        return [matches[entity_id] for entity_id in sorted(matches)], False

    def resolve(
        self,
        value: str,
        system: str,
        *,
        domains: frozenset[str] | None,
        context: ResolutionContext,
        deadline: float | None,
    ) -> ResolutionResult:
        """Make an unranked exact-code decision from eligible IDs."""
        from resolvekit._core.engine.multi_runner import scoped

        domains, context = scoped(self._runner, domains, context)
        try:
            check_deadline(deadline)
            matches, filtered = self._matches(
                system, value, context, domains=domains, deadline=deadline
            )
            check_deadline(deadline)
            if not matches:
                result = ResolutionResult(
                    status=ResolutionStatus.NO_MATCH,
                    reasons=(
                        ReasonCode.FILTERED_BY_CONSTRAINT
                        if filtered
                        else ReasonCode.NO_CANDIDATES,
                    ),
                    query_text=value,
                )
                if filtered:
                    result._applied_rules = self._filter_rules(
                        value, system, domains=domains, context=context
                    )
                    result = self._with_dates(result, system, domains, context)
            elif len(matches) == 1:
                pack_id, entity_id = matches[0]
                check_deadline(deadline)
                result = ResolutionResult(
                    status=ResolutionStatus.RESOLVED,
                    entity_id=entity_id,
                    pack_id=pack_id,
                    match_tier=MatchTier.EXACT_CODE,
                    reasons=(ReasonCode.EXACT_CODE_MATCH,),
                    query_text=value,
                )
            else:
                candidates = tuple(
                    CandidateSummary(entity_id=entity_id, pack_id=pack_id)
                    for pack_id, entity_id in matches
                )
                result = ResolutionResult(
                    status=ResolutionStatus.AMBIGUOUS,
                    candidates=candidates[:10],
                    reasons=(ReasonCode.AMBIGUOUS_MULTIPLE_EXACT,),
                    query_text=value,
                )
                result._explicit_candidates = candidates
        except TimeoutError:
            result = _TIMEOUT_RESULT.model_copy(update={"query_text": value})

        return result

    def _with_dates(
        self,
        result: ResolutionResult,
        system: str,
        domains: frozenset[str] | None,
        context: ResolutionContext,
    ) -> ResolutionResult:
        """List the owners of a code that only the date of the context removed."""
        if context.as_of is None:
            return result
        matches, _ = self._matches(
            system,
            result.query_text or "",
            context.model_copy(update={"as_of": None}),
            domains=domains,
            deadline=None,
        )
        owners = [Owner(pack or "", eid, MatchTier.EXACT_CODE) for pack, eid in matches]
        return (
            ruled_out_by_date(result, owners, context.as_of, self.get_entity) or result
        )

    def _filter_rules(
        self,
        value: str,
        system: str,
        *,
        domains: frozenset[str] | None,
        context: ResolutionContext,
    ) -> tuple[str, ...]:
        """Name the filters that removed every owner of a code.

        The code is looked up again, so that other lookups need no trace.
        """
        trace = MemoryTraceSink()
        self._matches(
            system, value, context, domains=domains, deadline=None, trace=trace
        )
        return tuple(filter_rules(trace.get_events(), removed="candidates"))

    def get_entity(self, pack_id: str | None, entity_id: str) -> EntityRecord | None:
        from resolvekit._core.engine.multi_runner import MultiPackRunner

        if pack_id is not None and isinstance(self._runner, MultiPackRunner):
            return self._runner.store_for_domain(pack_id).get_entity(entity_id)
        return self._runner.get_entity(entity_id)
