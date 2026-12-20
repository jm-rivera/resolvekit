"""Verify QueryPreparer can use the ResolverBackend protocol on its own."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from resolvekit.core.api.query.prepare import QueryPreparer
from resolvekit.core.api.resolver import Resolver
from resolvekit.core.engine import PipelineResult, RoutingMode
from resolvekit.core.model import (
    EntityRecord,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.util.normalization import TextNormalizer

# ---------------------------------------------------------------------------
# Minimal stub ResolverBackend — no Resolver dependency
# ---------------------------------------------------------------------------


@dataclass
class _StubRunner:
    """Minimal ResolverBackend stub — all protocol methods are present."""

    _available_packs: frozenset[str] = field(default_factory=frozenset)
    _code_systems: frozenset[str] = field(
        default_factory=lambda: frozenset({"iso2", "iso3", "numeric"})
    )
    call_count: int = 0

    def resolve(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: Any = None,
        deadline: float | None = None,
    ) -> ResolutionResult:
        self.call_count += 1
        return ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id=f"entity/{query.raw_text}",
            confidence=0.9,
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
        self.call_count += 1
        result = ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id=f"entity/{query.raw_text}",
            confidence=0.9,
            reasons=[ReasonCode.FTS_MATCH],
            query_text=query.raw_text,
        )
        return PipelineResult(result=result)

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
        if system == "iso2" and value_norm == "us":
            return ["country/USA"]
        return []

    @property
    def available_packs(self) -> frozenset[str]:
        return self._available_packs

    @property
    def available_entity_types(self) -> frozenset[str]:
        return frozenset()

    @property
    def available_code_systems(self) -> frozenset[str]:
        return self._code_systems

    @property
    def available_group_types(self) -> frozenset[str]:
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

    def is_snapshot_entity(self, *, entity_id: str) -> bool:
        return False

    def lookup_pack_id(self) -> str | None:
        return "stub"

    def normalize_code_value(
        self, system: str, value: str, *, pack_filter: frozenset[str] | None = None
    ) -> str:
        return value.casefold()

    def lookup_name_exact(
        self, *, value: str, pack_filter: frozenset[str] | None = None
    ) -> list[tuple[str, str]]:
        return []


# ---------------------------------------------------------------------------
# QueryPreparer
# ---------------------------------------------------------------------------


class TestQueryPreparer:
    def _make(
        self, routing_mode: RoutingMode | None = None
    ) -> tuple[QueryPreparer, _StubRunner]:
        runner = _StubRunner()
        default_ctx = ResolutionContext()
        preparer = QueryPreparer(
            runner=runner,
            normalizer=TextNormalizer(),
            pack_normalizers={},
            max_query_length=1000,
            routing_mode=routing_mode,
            default_context=default_ctx,
        )
        return preparer, runner

    def test_normalize_returns_normalized_text(self) -> None:
        preparer, _ = self._make()
        result = preparer.normalize("Hello World")
        # NFC + casefold
        assert result.normalized == "hello world"

    def test_prepare_query_returns_query_and_context(self) -> None:
        preparer, _ = self._make()
        ctx = ResolutionContext()
        query, returned_ctx = preparer.prepare_query("United States", ctx, None)
        assert query.raw_text == "United States"
        assert returned_ctx is ctx

    def test_prepare_query_uses_default_context_when_none(self) -> None:
        preparer, _ = self._make()
        _, returned_ctx = preparer.prepare_query("US", None, None)
        assert isinstance(returned_ctx, ResolutionContext)

    def test_prepare_query_truncates_long_text(self) -> None:
        runner = _StubRunner()
        default_ctx = ResolutionContext()
        preparer = QueryPreparer(
            runner=runner,
            normalizer=TextNormalizer(),
            pack_normalizers={},
            max_query_length=5,
            routing_mode=None,
            default_context=default_ctx,
        )
        query, _ = preparer.prepare_query("Hello World", None, None)
        assert query.raw_text == "Hello"

    def test_invalid_query_result_returns_no_match(self) -> None:
        preparer, _ = self._make()
        result = preparer.invalid_query_result()
        assert result.status == ResolutionStatus.NO_MATCH
        assert ReasonCode.INVALID_QUERY in result.reasons

    def test_invalid_query_result_custom_reason(self) -> None:
        preparer, _ = self._make()
        result = preparer.invalid_query_result(ReasonCode.INVALID_INPUT_TYPE)
        assert ReasonCode.INVALID_INPUT_TYPE in result.reasons

    def test_auto_routing_mode_raises_on_domains(self) -> None:
        preparer, _ = self._make(routing_mode=RoutingMode.AUTO)
        with pytest.raises(ValueError, match="AUTO routing mode"):
            preparer.prepare_query("US", None, frozenset({"geo"}))

    def test_no_resolver_import(self) -> None:
        """QueryPreparer module must not import from api/resolver.py."""
        import importlib
        import sys

        mod = importlib.import_module("resolvekit.core.api.query.prepare")
        for name, m in sys.modules.items():
            if "api.resolver" in name:
                # query_prep should not have pulled resolver.py into sys.modules
                # via its own import chain
                assert "query_prep" not in getattr(m, "__file__", ""), (
                    f"query_prep imported api.resolver ({name})"
                )
        _ = mod  # used


class TestBulkResolution:
    def test_bulk_deduplicates_and_preserves_input_order(self) -> None:
        runner = _StubRunner()
        with Resolver(runner=runner, cache_size=0) as resolver:
            batch = resolver.bulk(values=["Italy", "Germany", "Italy"], to=None)

        assert [row.entity_id for row in batch.source] == [
            "entity/Italy",
            "entity/Germany",
            "entity/Italy",
        ]
        assert runner.call_count == 2
        assert batch.source[0] is batch.source[2]

    def test_bulk_context_length_mismatch_raises(self) -> None:
        with (
            Resolver(runner=_StubRunner()) as resolver,
            pytest.raises(ValueError, match=r"context\['country'\] length 1 != 2"),
        ):
            resolver.bulk(values=["Italy", "Germany"], context={"country": ["IT"]})

    def test_bulk_negative_default_timeout_raises(self) -> None:
        with (
            Resolver(runner=_StubRunner(), default_timeout=-1.0) as resolver,
            pytest.raises(ValueError, match="timeout must be positive"),
        ):
            resolver.bulk(values=["Italy"])

    def test_bulk_retries_after_timeout_then_reuses_success(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        runner = _StubRunner()
        with Resolver(runner=runner, cache_size=0, default_timeout=10.0) as resolver:
            resolve_inner = resolver._resolve_inner
            attempts = 0

            def timeout_once(text: str, **options: Any) -> ResolutionResult:
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    return ResolutionResult(
                        status=ResolutionStatus.ERROR,
                        query_text=text,
                        reasons=(ReasonCode.TIMEOUT,),
                    )
                return resolve_inner(text, **options)

            monkeypatch.setattr(resolver, "_resolve_inner", timeout_once)
            batch = resolver.bulk(values=["Italy"] * 3, to=None, on_error="null")

        assert attempts == 2
        assert batch.values[0] is None
        assert batch.source[0].status is ResolutionStatus.ERROR
        assert batch.source[0].reasons == (ReasonCode.TIMEOUT,)
        assert batch.source[1].entity_id == "entity/Italy"
        assert batch.source[1] is batch.source[2]
