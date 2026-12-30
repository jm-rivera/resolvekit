"""Unit tests for apply_to_pivot and coerce_to_str_list, without a Resolver."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import pytest

from resolvekit._core.api._pivot import apply_to_pivot
from resolvekit._core.api.output_spec import compile_output_spec
from resolvekit._core.model import (
    EntityRecord,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.parse.engine import coerce_to_str_list
from resolvekit._core.parse.result import ParsedEntity


@dataclass
class _MockRunner:
    entities: dict[str, EntityRecord] = field(default_factory=dict)
    store_raises: bool = False

    def store_for_domain(self, domain: str) -> Any:
        if self.store_raises:
            raise ValueError(f"no store for {domain!r}")
        raise NotImplementedError("store not configured for this test")

    def get_entity(self, entity_id: str) -> EntityRecord | None:
        return self.entities.get(entity_id)

    # Satisfy the rest of the ResolverBackend protocol as no-ops.
    @property
    def available_packs(self) -> frozenset[str]:
        return frozenset()

    @property
    def available_entity_types(self) -> frozenset[str]:
        return frozenset()

    @property
    def available_code_systems(self) -> frozenset[str]:
        return frozenset()

    def resolve(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError

    def resolve_detailed(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def lookup_code(self, *args: Any, **kwargs: Any) -> list[str]:
        return []

    def lookup_name_exact(self, *args: Any, **kwargs: Any) -> list[tuple[str, str]]:
        return []

    def lookup_code_attributed(
        self, *args: Any, **kwargs: Any
    ) -> list[tuple[str, str]]:
        return []

    def get_relations_as_of(self, *args: Any, **kwargs: Any) -> frozenset[str]:
        return frozenset()

    def get_reverse_relations(self, *args: Any, **kwargs: Any) -> list[str]:
        return []

    def get_pack_group_types(self, *args: Any, **kwargs: Any) -> frozenset[str]:
        return frozenset()

    def lookup_pack_id(self) -> str | None:
        return None

    def list_entities_by_type(self, *args: Any, **kwargs: Any) -> list[EntityRecord]:
        return []


def _make_entity(
    entity_id: str = "country/USA",
    canonical_name: str = "United States",
    iso3: str = "USA",
) -> EntityRecord:
    from resolvekit._core.model.entity import CodeRecord

    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.country",
        canonical_name=canonical_name,
        canonical_name_norm=canonical_name.lower(),
        names=[],
        codes=[CodeRecord(system="iso3", value=iso3, value_norm=iso3.lower())],
    )


def _make_parsed_entity(
    entity_id: str = "country/USA",
    pack_id: str | None = "geo",
    status: ResolutionStatus = ResolutionStatus.RESOLVED,
) -> ParsedEntity:
    resolution = ResolutionResult(
        status=status,
        entity_id=entity_id if status == ResolutionStatus.RESOLVED else None,
        score=0.9 if status == ResolutionStatus.RESOLVED else None,
        reasons=[],
        query_text="test",
    )
    return ParsedEntity(
        surface="test",
        start=0,
        end=4,
        entity_id=entity_id if status == ResolutionStatus.RESOLVED else None,
        entity_type="geo.country" if status == ResolutionStatus.RESOLVED else None,
        pack_id=pack_id if status == ResolutionStatus.RESOLVED else None,
        status=status,
        score=0.9 if status == ResolutionStatus.RESOLVED else None,
        resolution=resolution,
    )


_ISO3 = compile_output_spec("iso3", "null", known_names=frozenset())


class TestApplyToPivotFallback:
    """When store_for_domain raises ValueError, get_entity is used per entity."""

    def test_fallback_populates_output(self) -> None:
        entity = _make_entity()
        runner = _MockRunner(entities={"country/USA": entity}, store_raises=True)

        entities = [_make_parsed_entity(entity_id="country/USA", pack_id="geo")]
        result = apply_to_pivot(entities, _ISO3, runner=runner)

        assert len(result) == 1
        assert result[0].output == "USA"

    def test_fallback_per_entity_miss_leaves_output_none(self) -> None:
        runner = _MockRunner(entities={}, store_raises=True)

        entities = [_make_parsed_entity(entity_id="country/USA", pack_id="geo")]
        result = apply_to_pivot(entities, _ISO3, runner=runner)

        assert len(result) == 1
        assert result[0].output is None

    def test_nil_span_skipped_by_fallback(self) -> None:
        runner = _MockRunner(store_raises=True)

        nil_entity = _make_parsed_entity(
            entity_id="country/USA",
            pack_id="geo",
            status=ResolutionStatus.NO_MATCH,
        )
        result = apply_to_pivot([nil_entity], _ISO3, runner=runner)

        assert len(result) == 1
        assert result[0].output is None

    def test_bulk_hydration_is_pack_qualified_and_deduplicates_only_within_pack(
        self,
    ) -> None:
        shared_id = "country/USA"
        missing_id = "country/missing"
        calls: list[tuple[str, list[str]]] = []

        class _MockStore:
            def __init__(self, pack: str) -> None:
                self.pack = pack

            def bulk_get_entities(
                self, entity_ids: list[str]
            ) -> dict[str, EntityRecord]:
                calls.append((self.pack, entity_ids))
                return {
                    shared_id: _make_entity(
                        iso3={"geo": "USA", "other": "ALT"}[self.pack]
                    )
                }

        class _SuccessRunner(_MockRunner):
            def store_for_domain(self, domain: str) -> _MockStore:
                return _MockStore(domain)

        runner = _SuccessRunner(
            entities={missing_id: _make_entity(entity_id=missing_id)}
        )
        entities = [
            _make_parsed_entity(pack_id="other"),
            _make_parsed_entity(pack_id="geo"),
            _make_parsed_entity(pack_id="other"),
            _make_parsed_entity(entity_id=missing_id, pack_id="geo"),
        ]
        result = apply_to_pivot(entities, _ISO3, runner=runner)

        assert [entity.output for entity in result] == ["ALT", "USA", "ALT", None]
        assert result[3] is entities[3]
        assert calls == [("other", [shared_id]), ("geo", [shared_id, missing_id])]

    def test_missing_pack_falls_back_to_unqualified_lookup(self) -> None:
        class _UnavailableRunner(_MockRunner):
            def store_for_domain(self, domain: str) -> Any:
                assert domain == ""
                raise ValueError

        entity = _make_entity()
        runner = _UnavailableRunner(entities={entity.entity_id: entity})
        result = apply_to_pivot(
            [_make_parsed_entity(pack_id=None)], _ISO3, runner=runner
        )

        assert result[0].output == "USA"

    @pytest.mark.parametrize("error", [ValueError, AttributeError])
    def test_an_error_of_the_store_is_raised(self, error: type[Exception]) -> None:
        class _FailingStore:
            def bulk_get_entities(self, entity_ids: list[str]) -> Any:
                raise error

        class _FailingRunner(_MockRunner):
            def store_for_domain(self, domain: str) -> _FailingStore:
                return _FailingStore()

        entity = _make_entity()
        runner = _FailingRunner(entities={entity.entity_id: entity})
        with pytest.raises(error):
            apply_to_pivot([_make_parsed_entity()], _ISO3, runner=runner)

    def test_to_none_returns_unchanged(self) -> None:
        runner = _MockRunner()
        entities = [_make_parsed_entity()]
        result = apply_to_pivot(entities, None, runner=runner)
        assert result is entities


class TestCoerceToStrList:
    @pytest.mark.parametrize(
        "value, expected",
        [
            (None, ""),
            (float("nan"), ""),
            (3, "3"),
            ("x", "x"),
            (0, "0"),
            (math.nan, ""),
        ],
    )
    def test_coerce_parametrized(self, value: Any, expected: str) -> None:
        result = coerce_to_str_list([value])
        assert result == [expected]

    def test_empty_input(self) -> None:
        assert coerce_to_str_list([]) == []

    def test_mixed_list(self) -> None:
        result = coerce_to_str_list([None, float("nan"), 3, "x"])
        assert result == ["", "", "3", "x"]
