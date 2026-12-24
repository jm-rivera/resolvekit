"""Bind Custom exact evidence roles to private candidate sources."""

from __future__ import annotations

import math
import os
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import replace
from threading import Lock
from weakref import WeakValueDictionary

from resolvekit.capabilities._source import (
    CUSTOM_BUILTIN_IDS,
    EvidenceRole,
    SourceCapability,
)
from resolvekit.core.engine import CandidateSource
from resolvekit.core.engine.interfaces import ExactSourceError
from resolvekit.core.explain import NullTraceSink
from resolvekit.core.explain.events import EventType, TraceEvent
from resolvekit.core.explain.helpers import emit_candidate_evidence, trace_enabled
from resolvekit.core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
    ReasonCode,
)
from resolvekit.core.store import EntityStore

_ROLES = {
    "exact_code": (MatchTier.EXACT_CODE, ReasonCode.EXACT_CODE_MATCH),
    "exact_name": (MatchTier.EXACT_NAME, ReasonCode.EXACT_NAME_MATCH),
}
_issued: WeakValueDictionary[int, CandidateSource] = WeakValueDictionary()
_issued_lock = Lock()
_SOURCE_TRACE = NullTraceSink()


def _reset_lock_after_fork() -> None:
    global _issued_lock
    _issued_lock = Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_lock_after_fork)


def bind_sources(
    declarations: Sequence[SourceCapability],
    cleanup: ExitStack | None,
) -> dict[EvidenceRole, list[CandidateSource]]:
    """Instantiate each validated factory and bind its pack-owned role."""
    by_role: dict[EvidenceRole, list[CandidateSource]] = {
        "exact_code": [],
        "exact_name": [],
    }
    with ExitStack() as staged:
        names: set[str] = set()
        reserved_ids = {declaration.id for declaration in declarations}
        for declaration in declarations:
            reserved_names = (
                CUSTOM_BUILTIN_IDS | (reserved_ids - {declaration.id}) | names
            )
            source = _new_source(declaration, staged, reserved_names)
            names.add(source.name)
            by_role[declaration.provides].append(
                CompleteExactSource(
                    source, declaration.provides, declaration=declaration
                )
            )
        ownership = staged.pop_all()
        if cleanup is not None:
            cleanup.callback(ownership.close)
    return by_role


def _new_source(
    declaration: SourceCapability, cleanup: ExitStack, reserved_names: frozenset[str]
) -> CandidateSource:
    try:
        source = declaration._instantiate()
    except Exception as exc:
        parameters_hint = (
            " with its declared parameters mapping" if declaration.parameters else ""
        )
        raise ValueError(
            f"Factory for source {declaration.id!r} failed{parameters_hint}"
        ) from exc
    if not isinstance(source, CandidateSource):
        raise TypeError(
            f"Factory for source {declaration.id!r} must return a CandidateSource"
        )
    with _issued_lock:
        if id(source) in _issued:
            raise ValueError(
                f"Factory for source {declaration.id!r} must return a fresh CandidateSource"
            )
        _issued[id(source)] = source
    close = getattr(source, "close", None)
    if callable(close):
        cleanup.callback(close)

    name = source.name
    if not isinstance(name, str) or not name.strip():
        raise ValueError(
            f"Source {declaration.id!r} must have a nonempty CandidateSource name"
        )
    if name in reserved_names:
        raise ValueError(
            f"Source {declaration.id!r} has a colliding CandidateSource name {name!r}"
        )

    actual_tier = source.tier
    expected_tier, _ = _ROLES[declaration.provides]
    if actual_tier is not None and actual_tier != expected_tier:
        raise ValueError(
            f"Source {declaration.id!r} declares tier {actual_tier!r}; expected {expected_tier.value!r}"
        )
    if not source.supports(declaration.domain) or source.requires_existing_candidates:
        raise ValueError(
            f"Source {declaration.id!r} must generate candidates for {declaration.domain!r}"
        )
    return source


class CompleteExactSource(CandidateSource):
    """Provide one row of budget lookahead and record any unseen exact evidence."""

    def __init__(
        self,
        source: CandidateSource,
        role: EvidenceRole,
        *,
        declaration: SourceCapability | None = None,
    ) -> None:
        self._source = source
        self._source_name = source.name
        self._name = source.name if declaration is None else declaration.id
        self._tier, self._reason = _ROLES[role]
        self._version = declaration.version if declaration is not None else None

    @property
    def name(self) -> str:
        return self._name

    @property
    def reason_code(self) -> ReasonCode:
        return self._reason

    @property
    def tier(self) -> MatchTier:
        return self._tier

    def supports(self, domain_pack_id: str) -> bool:
        return domain_pack_id == "custom"

    def warm(self) -> None:
        self._source.warm()

    def _warm_from(self, store: EntityStore) -> None:
        self._source._warm_from(store)

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        probe = replace(ctx, budget=ctx.budget + 1, trace=_SOURCE_TRACE)
        try:
            records = self._source.generate(probe)
            if not isinstance(records, list):
                raise TypeError(
                    "CandidateSource.generate() must return a list of CandidateEvidence"
                )
            evidence = [self._bind_evidence(record) for record in records[: ctx.budget]]
            if self._version is not None and evidence:
                ids = {record.entity_id for record in evidence}
                known = ctx.store.entity_types_by_id(ids)
                if ids.difference(known):
                    raise ValueError(
                        "Evidence references entities outside the active Custom store"
                    )
        except Exception as exc:
            if trace_enabled(ctx.trace):
                ctx.trace.emit(
                    TraceEvent(
                        event_type=EventType.ERROR,
                        source=self.name,
                        data={"error_type": type(exc).__name__},
                    )
                )
            raise ExactSourceError(
                f"Source {self.name!r} failed to generate valid exact evidence"
            ) from exc
        incomplete = probe.incomplete or len(records) > ctx.budget
        if incomplete:
            ctx.mark_incomplete()
        if trace_enabled(ctx.trace):
            details = {}
            if self._version is not None:
                details["source_version"] = self._version
            if incomplete:
                details["reason"] = "incomplete_exact_evidence"
            emit_candidate_evidence(
                ctx.trace,
                self.name,
                evidence,
                query=ctx.text_norm,
                **details,
            )
        return evidence

    def _bind_evidence(self, record: CandidateEvidence) -> CandidateEvidence:
        if not isinstance(record, CandidateEvidence):
            raise TypeError("Expected a CandidateEvidence record")
        if self._version is None:
            return record
        if record.source_name not in (self._source_name, self._name):
            raise ValueError("Evidence cannot declare another source's name")
        if record.match_tier not in (None, self._tier):
            raise ValueError("Evidence tier conflicts with the declared source role")
        if record.signals:
            raise ValueError("Exact source contributions cannot supply scoring signals")
        if record.raw_score is not None and (
            not math.isfinite(record.raw_score) or not 0 <= record.raw_score <= 1
        ):
            raise ValueError("Evidence score must be finite and in [0, 1]")
        return record.model_copy(
            update={"source_name": self._name, "match_tier": self._tier}
        )
