"""Verify QueryPreparer can use the ResolverBackend protocol on its own."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pandas as pd
import pytest

from resolvekit.core.api.query.prepare import QueryPreparer
from resolvekit.core.api.resolver import Resolver
from resolvekit.core.engine import PipelineResult
from resolvekit.core.errors import UnknownDomainError
from resolvekit.core.explain import MemoryTraceSink
from resolvekit.core.model import (
    CandidateSummary,
    EntityRecord,
    MatchTier,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.util.normalization import TextNormalizer


@dataclass
class _StubRunner:
    """Stub with every ResolverBackend method."""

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
            score=0.9,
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
            score=0.9,
            reasons=[ReasonCode.FTS_MATCH],
            query_text=query.raw_text,
        )
        return PipelineResult(result=result)

    def close(self) -> None:
        pass

    def get_entity(self, entity_id: str) -> EntityRecord | None:
        return None

    def context_keys(self, domains: frozenset[str] | None = None) -> frozenset[str]:
        return frozenset({"country"})

    def store_for_domain(self, _domain: str) -> _StubRunner:
        return self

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
        return "stub"

    def normalize_code_value(
        self, system: str, value: str, *, pack_filter: frozenset[str] | None = None
    ) -> str:
        return value.casefold()

    def lookup_name_exact(
        self, *, value: str, pack_filter: frozenset[str] | None = None
    ) -> list[tuple[str, str]]:
        return []


class TestQueryPreparer:
    def _make(self) -> tuple[QueryPreparer, _StubRunner]:
        runner = _StubRunner()
        default_ctx = ResolutionContext()
        preparer = QueryPreparer(
            runner=runner,
            normalizer=TextNormalizer(),
            pack_normalizers={},
            max_query_length=1000,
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


class TestQueryDecisions:
    def test_only_text_is_truncated_and_both_long_inputs_bypass_cache(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        runner = _StubRunner()
        literal_values: list[str] = []

        def lookup_code(
            system: str, value_norm: str, *, pack_filter: frozenset[str] | None = None
        ) -> list[str]:
            literal_values.append(value_norm)
            return ["country/USA"] if value_norm == "long-code" else []

        monkeypatch.setattr(runner, "lookup_code", lookup_code)
        with Resolver(runner=runner, max_query_length=4, cache_size=8) as resolver:
            for _ in range(2):
                inferred = resolver.resolve("LONG-CODE")
                literal = resolver.resolve("LONG-CODE", from_system="iso2")
                assert inferred.entity_id == "entity/LONG"
                assert literal.entity_id == "country/USA"
                assert inferred.query_text == literal.query_text == "LONG-CODE"
            cache = resolver.diagnostics.cache.info()
            assert cache is not None
            assert (cache.hits, cache.misses, cache.currsize) == (0, 0, 0)
        assert runner.call_count == 2
        assert literal_values == ["long-code", "long-code"]

    def test_domain_checks_precede_cache_and_lookups(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        runner = _StubRunner(_available_packs=frozenset({"geo"}))
        with Resolver(runner=runner, cache_size=8) as resolver:
            assert resolver.resolve("France", domain="geo").is_resolved
            cache = resolver.diagnostics.cache.info()
            monkeypatch.setattr(runner, "_available_packs", frozenset({"org"}))
            with pytest.raises(UnknownDomainError, match="geo"):
                resolver.resolve("France", domain="geo")
            with pytest.raises(UnknownDomainError, match="geo"):
                resolver.resolve(None, domain="geo")
            assert resolver.diagnostics.cache.info() == cache

            for lookup in (
                {"text_or_id": "Germany"},
                {"text_or_id": "country/USA"},
                {"text_or_id": "N/A"},
                {"text_or_id": " "},
                {"text_or_id": "USA", "from_system": "iso3"},
            ):
                with pytest.raises(UnknownDomainError, match="geo"):
                    resolver.entity(**lookup, domain="geo")
        assert runner.call_count == 1

    def test_empty_and_omitted_domain_have_separate_cache_entries(self) -> None:
        with Resolver(runner=_StubRunner(), cache_size=8) as resolver:
            for domain in (None, []):
                for _ in range(2):
                    assert resolver.resolve_id(
                        "US", domain=domain, from_system="iso2"
                    ) == ("country/USA")
            cache = resolver.diagnostics.cache.info()
            assert cache is not None
            assert (cache.hits, cache.misses, cache.currsize) == (2, 2, 2)

    def test_snap_does_not_choose_between_two_owners_of_a_code(self) -> None:
        owners = tuple(
            CandidateSummary(entity_id=i, score=0.9, match_tier=MatchTier.EXACT_CODE)
            for i in ("x/a", "x/b")
        )

        class SharedCode(_StubRunner):
            def resolve_detailed(self, *_: Any, **__: Any) -> PipelineResult:
                return PipelineResult(
                    result=ResolutionResult(
                        status=ResolutionStatus.AMBIGUOUS, candidates=owners
                    )
                )

        with Resolver(runner=SharedCode()) as resolver:
            assert resolver.snap(query="X1", candidates=["x/a", "x/b"]) is None
            assert resolver.snap(query="X1", candidates=["x/b"]) == "x/b"

    def test_aggregate_trace_and_per_call_capture_keep_cache_policy(self) -> None:
        aggregate = MemoryTraceSink()
        with Resolver.from_modules(
            module_ids=["geo.countries"], trace=aggregate, warm=False, cache_size=8
        ) as resolver:
            assert resolver.resolve_id("France") == "country/FRA"
            events = aggregate.get_events()
            assert events
            assert resolver.resolve_id("France") == "country/FRA"
            assert aggregate.get_events() == events

            explained = resolver.resolve_explained("France", verbosity="full")
            assert explained.result.entity_id == "country/FRA"
            assert explained.scorecard.trace_events
            assert aggregate.get_events() == events
            cache = resolver.diagnostics.cache.info()
            assert cache is not None
            assert (cache.hits, cache.misses, cache.currsize) == (1, 1, 1)

    def test_detailed_callback_runs_before_group_preference(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        runner = _StubRunner()
        observed: list[str | None] = []

        def prefer_group(result: ResolutionResult) -> ResolutionResult:
            assert observed == ["entity/France"]
            return result.model_copy(update={"entity_id": "group/preferred"})

        def capture(query: Query, details: PipelineResult) -> None:
            assert query.raw_text == "France"
            observed.append(details.result.entity_id)

        with Resolver(runner=runner, cache_size=8) as resolver:
            monkeypatch.setattr(resolver._resolve_flow, "_prefer_group", prefer_group)
            result = resolver._resolve_flow.resolve_row(
                "France",
                normalized_domain=None,
                context=None,
                include_entity=False,
                timeout=None,
                on_detailed=capture,
                trace_sink=MemoryTraceSink(),
            )
            assert result.entity_id == "group/preferred"
            cache = resolver.diagnostics.cache.info()
            assert cache is not None
            assert (cache.hits, cache.misses, cache.currsize) == (0, 0, 0)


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
            resolver.bulk(
                values=["Italy", "Germany"], context={"country": pd.Series(["IT"])}
            )

    def test_bulk_retries_after_timeout_then_reuses_success(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        runner = _StubRunner()
        with Resolver(runner=runner, cache_size=0, default_timeout=10.0) as resolver:
            resolve_inner = resolver._resolve_flow.resolve_row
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

            monkeypatch.setattr(resolver._resolve_flow, "resolve_row", timeout_once)
            batch = resolver.bulk(values=["Italy"] * 3, to=None, on_error="null")

        assert attempts == 2
        assert batch.values[0] is None
        assert batch.source[0].status is ResolutionStatus.ERROR
        assert batch.source[0].reasons == (ReasonCode.TIMEOUT,)
        assert batch.source[1].entity_id == "entity/Italy"
        assert batch.source[1] is batch.source[2]
