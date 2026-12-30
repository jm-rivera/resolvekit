"""Tests for resolve() over a minimal backend, and for the deadline it passes on."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import pytest

from resolvekit._core.api.resolver import Resolver
from resolvekit._core.engine.interfaces import PipelineResult
from resolvekit._core.errors import UnknownDomainError
from resolvekit._core.model import (
    EntityRecord,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)


@dataclass
class _FakeBackend:
    """Minimal ResolverBackend that tracks calls and returns synthetic results."""

    _available: frozenset[str] = field(default_factory=frozenset)

    def resolve(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: Any = None,
        deadline: float | None = None,
    ) -> ResolutionResult:
        return ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id="country/USA",
            score=0.95,
            reasons=[ReasonCode.FTS_MATCH],
            query_text=query.raw_text,
        )

    def resolve_detailed(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: Any = None,
        deadline: float | None = None,
    ) -> PipelineResult:
        result = ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id="country/USA",
            score=0.95,
            reasons=[ReasonCode.FTS_MATCH],
            query_text=query.raw_text,
        )
        return PipelineResult(result=result, pack_id="geo")

    def close(self) -> None:
        pass

    def get_entity(self, entity_id: str) -> EntityRecord | None:
        return None

    def lookup_code(
        self,
        system: str,
        value_norm: str,
        *,
        pack_filter: frozenset[str] | None = None,
    ) -> list[str]:
        return []

    @property
    def available_packs(self) -> frozenset[str]:
        return self._available

    @property
    def available_entity_types(self) -> frozenset[str]:
        return frozenset()

    @property
    def available_code_systems(self) -> frozenset[str]:
        return frozenset()

    def get_reverse_relations(
        self, *, entity_id: str, relation_type: str, as_of: Any = None
    ) -> list[str]:
        return []

    def get_relations_as_of(
        self, *, entity_id: str, relation_type: str, as_of: Any
    ) -> frozenset[str]:
        return frozenset()

    def list_entities_by_type(self, *, entity_type: str) -> list[EntityRecord]:
        return []

    def get_pack_group_types(self, *, pack_id: str) -> frozenset[str]:
        return frozenset()

    def lookup_pack_id(self) -> str | None:
        return None

    def lookup_name_exact(
        self, *, value: str, pack_filter: frozenset[str] | None = None
    ) -> list[tuple[str, str]]:
        return []


def _make_resolver() -> tuple[Resolver, _FakeBackend]:
    backend = _FakeBackend()
    resolver = Resolver(backend, cache_size=0)
    return resolver, backend


class TestResolveReturnType:
    def test_resolve_returns_resolution_result(self) -> None:
        resolver, _ = _make_resolver()
        result = resolver.resolve("United States")
        assert isinstance(result, ResolutionResult)
        assert not isinstance(result, PipelineResult)

    def test_resolve_status_is_resolved(self) -> None:
        resolver, _ = _make_resolver()
        result = resolver.resolve("United States")
        assert result.status == ResolutionStatus.RESOLVED

    def test_a_domain_that_the_backend_does_not_declare_is_refused(self) -> None:
        with Resolver(_FakeBackend(), warm=False) as resolver:
            with pytest.raises(UnknownDomainError):
                resolver.resolve("United States", domain="geo")

    def test_resolve_non_string_returns_no_match(self) -> None:
        resolver, _ = _make_resolver()
        result = resolver.resolve(None)  # type: ignore[arg-type]
        assert isinstance(result, ResolutionResult)
        assert result.status == ResolutionStatus.NO_MATCH

    def test_resolve_empty_string_returns_no_match(self) -> None:
        resolver, _ = _make_resolver()
        result = resolver.resolve("")
        assert isinstance(result, ResolutionResult)
        assert result.status == ResolutionStatus.NO_MATCH


@dataclass
class _DeadlineCapturingBackend(_FakeBackend):
    """Records the deadline passed by resolve for inspection."""

    captured_deadline: float | None = field(default=None, init=False)

    def resolve(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: Any = None,
        deadline: float | None = None,
    ) -> ResolutionResult:
        self.captured_deadline = deadline
        return super().resolve(query, context, trace_sink=trace_sink, deadline=deadline)


class TestDeadline:
    def test_positive_timeout_produces_future_deadline(self) -> None:
        """The deadline is a monotonic timestamp, so it is later than now."""
        backend = _DeadlineCapturingBackend()
        resolver = Resolver(backend, cache_size=0)
        before = time.monotonic()
        resolver.resolve("United States", timeout=5.0)
        assert backend.captured_deadline is not None
        assert backend.captured_deadline > before

    def test_tiny_timeout_produces_near_deadline(self) -> None:
        backend = _DeadlineCapturingBackend()
        resolver = Resolver(backend, cache_size=0)
        before = time.monotonic()
        resolver.resolve("United States", timeout=0.001)
        after = time.monotonic()
        assert backend.captured_deadline is not None
        assert backend.captured_deadline >= before + 0.001
        assert backend.captured_deadline <= after + 0.001

    def test_no_timeout_passes_none_deadline(self) -> None:
        backend = _DeadlineCapturingBackend()
        resolver = Resolver(backend, cache_size=0)
        resolver.resolve("United States")
        assert backend.captured_deadline is None


@dataclass
class _AmbiguousGroupBackend(_FakeBackend):
    """Returns a raw AMBIGUOUS result whose top-2 holds exactly one group-typed
    candidate, so the group-preference tiebreak should promote it to RESOLVED.
    """

    def _raw_ambiguous(self, query: Query) -> ResolutionResult:
        from resolvekit._core.model import CandidateSummary

        return ResolutionResult(
            status=ResolutionStatus.AMBIGUOUS,
            reasons=[ReasonCode.AMBIGUOUS_LOW_GAP],
            query_text=query.raw_text,
            candidates=[
                CandidateSummary(
                    entity_id="group/EU",
                    score=0.80,
                    entity_type="geo.group",
                    pack_id="geo",
                ),
                CandidateSummary(
                    entity_id="country/FRA",
                    score=0.79,
                    entity_type="geo.country",
                    pack_id="geo",
                ),
            ],
        )

    def resolve(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: Any = None,
        deadline: float | None = None,
    ) -> ResolutionResult:
        return self._raw_ambiguous(query)

    def resolve_detailed(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: Any = None,
        deadline: float | None = None,
    ) -> PipelineResult:
        return PipelineResult(result=self._raw_ambiguous(query), pack_id="geo")

    def get_pack_group_types(self, *, pack_id: str) -> frozenset[str]:
        return frozenset({"geo.group"}) if pack_id == "geo" else frozenset()


def test_group_preference_is_applied_and_explained() -> None:
    with Resolver(_AmbiguousGroupBackend(), cache_size=8) as resolver:
        first = resolver.resolve("EU")
        cached = resolver.resolve("EU")
        for shown in (first, cached, first.explain()):
            assert shown.status == ResolutionStatus.RESOLVED
            assert shown.entity_id == "group/EU"
            assert tuple(shown.reasons) == (ReasonCode.GROUP_PREFERENCE_TIEBREAK,)
        info = resolver.diagnostics.cache.info()
        assert info is not None and info.hits == 1


def test_unattributed_third_party_search_preserves_bare_id_hydration() -> None:
    from resolvekit._core.model import (
        Candidate,
        CandidateEvidence,
        CandidateSummary,
        MatchTier,
        RetrievalSummary,
        ScoreSummary,
    )

    class LegacyBackend(_FakeBackend):
        def resolve_detailed(self, query, context, *, trace_sink=None, deadline=None):
            return PipelineResult(
                result=ResolutionResult(
                    status=ResolutionStatus.RESOLVED,
                    entity_id="legacy/1",
                    candidates=(CandidateSummary(entity_id="legacy/1"),),
                ),
                pack_id="legacy",
                candidates=[
                    Candidate(
                        entity_id=entity_id,
                        sources=[
                            CandidateEvidence(
                                entity_id=entity_id,
                                source_name="legacy",
                                match_tier=MatchTier.FALLBACK,
                            )
                        ],
                        retrieval=RetrievalSummary(best_source="legacy", best_rank=1),
                        scores=ScoreSummary(raw_score=1.0, calibrated_score=0.9),
                    )
                    for entity_id in ("legacy/1", "legacy/2")
                ],
            )

        def resolve(self, query, context, *, trace_sink=None, deadline=None):
            return self.resolve_detailed(query, context).result

        def get_entity(self, entity_id: str) -> EntityRecord | None:
            assert entity_id == "legacy/2"
            return EntityRecord(
                entity_id=entity_id,
                entity_type="legacy.item",
                canonical_name="Legacy item",
                canonical_name_norm="legacy item",
            )

    with Resolver(LegacyBackend(), warm=False) as resolver:
        winner, overflow = resolver.diagnostics.search("legacy", top_k=2)
        assert winner.entity_id == "legacy/1"
        assert overflow.entity_id == "legacy/2"
        assert overflow.pack_id == "legacy"
        assert overflow.canonical_name == "Legacy item"
        assert overflow.entity_type == "legacy.item"
        explained = resolver.resolve("legacy").explain()
        assert explained.primary_source == "legacy"
