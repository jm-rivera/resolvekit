"""Tests for adapter_builder injection into build() and resume()."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from resolvekit.builder.api import build, inspect, resume
from resolvekit.builder.models import (
    BuildOptions,
    BuildPlan,
    EntityFilter,
    ModuleRecipe,
)
from resolvekit.builder.sources.datacommons.models import (
    NormalizedChunk,
    NormalizedCode,
    NormalizedEntity,
    NormalizedName,
    NormalizedRelation,
    RawChunk,
    RawEntity,
    RawRelation,
)
from resolvekit.builder.state import RunStateStore


class _StubAdapter:
    """Minimal static adapter sufficient to drive a geo build."""

    def __init__(self, domain: str, entities: dict[str, dict[str, Any]]) -> None:
        self.domain = domain
        self.entities = entities

    def discover_entities(self, domain: str) -> list[str]:
        return sorted(self.entities)

    def discover_entities_filtered(
        self,
        domain: str,
        include_entity_types: list[str],
        include_relation_targets: bool,
    ) -> list[str]:
        _ = include_relation_targets
        ids = self.discover_entities(domain)
        if not include_entity_types:
            return ids
        allowed = {t.strip() for t in include_entity_types if t.strip()}
        return [eid for eid in ids if self.entities[eid]["entity_type"] in allowed]

    def fetch_raw_chunk(self, domain: str, entity_ids: list[str]) -> RawChunk:
        chunk = RawChunk()
        for eid in entity_ids:
            row = self.entities[eid]
            chunk.entities[eid] = RawEntity(
                entity_type=row["entity_type"], canonical_name=row["name"]
            )
            chunk.relations[eid] = [
                RawRelation(relation_type="contained_in", target_id=pid)
                for pid in row.get("parents", [])
            ]
        return chunk

    def normalize_raw_chunk(
        self,
        domain: str,
        raw_chunk: RawChunk,
    ) -> NormalizedChunk:
        rows = NormalizedChunk()
        for entity_id, entity in raw_chunk.entities.items():
            name = entity.canonical_name
            rows.entities.append(
                NormalizedEntity(
                    entity_id=entity_id,
                    entity_type=entity.entity_type,
                    canonical_name=name,
                    canonical_name_norm=name.casefold(),
                    attrs_json=entity.attrs_json,
                )
            )
            rows.names.append(
                NormalizedName(
                    entity_id=entity_id,
                    name_kind="canonical",
                    value=name,
                    value_norm=name.casefold(),
                    is_preferred=1,
                )
            )
            rows.codes.append(
                NormalizedCode(
                    entity_id=entity_id,
                    system="dcid",
                    value=entity_id,
                    value_norm=entity_id.casefold(),
                )
            )
            rows.relations.extend(
                NormalizedRelation(
                    entity_id=entity_id,
                    relation_type=relation.relation_type,
                    target_id=relation.target_id,
                )
                for relation in raw_chunk.relations[entity_id]
            )
        return rows


def _make_plan(tmp_path: Path) -> BuildPlan:
    options = BuildOptions(
        build_root=tmp_path / "build",
        datapacks_root=tmp_path / "datapacks",
        reports_root=tmp_path / "reports",
        max_workers=1,
        chunk_size=1,
        max_retries=1,
        retry_base_delay_sec=0.0,
        retry_max_delay_sec=0.0,
    )
    recipe = ModuleRecipe(
        module_id="geo.world",
        domain="geo",
        include_symspell=False,
    )
    return BuildPlan(recipes=[recipe], options=options)


def _make_stub_adapter() -> _StubAdapter:
    entities: dict[str, dict[str, Any]] = {
        "region/NAM": {
            "entity_type": "geo.region",
            "name": "North America",
            "parents": [],
        },
        "country/USA": {
            "entity_type": "geo.country",
            "name": "United States",
            "parents": ["region/NAM"],
        },
    }
    return _StubAdapter(domain="geo", entities=entities)


def test_build_with_injected_adapter_builder_succeeds_without_monkeypatch(
    tmp_path: Path,
) -> None:
    stub = _make_stub_adapter()

    outcome = build(
        _make_plan(tmp_path),
        adapter_builder=lambda _plan: {"geo": stub},
    )

    assert outcome.status.value == "success", outcome.errors


class _UnfilteredAdapter:
    """Has only the required adapter methods, and lists one entity twice."""

    def __init__(self, stub: _StubAdapter) -> None:
        self._stub = stub
        self.fetch_raw_chunk = stub.fetch_raw_chunk
        self.normalize_raw_chunk = stub.normalize_raw_chunk

    def discover_entities(self, domain: str) -> list[str]:
        ids = self._stub.discover_entities(domain)
        return [*ids, ids[0]]


def test_typed_recipe_with_an_adapter_that_cannot_filter(tmp_path: Path) -> None:
    adapter = _UnfilteredAdapter(_make_stub_adapter())
    plan = _make_plan(tmp_path)
    typed = plan.recipes[0].model_copy(
        update={"entity_filter": EntityFilter(include_entity_types=["geo.country"])}
    )
    plan = plan.model_copy(update={"recipes": [typed]})

    outcome = build(plan, adapter_builder=lambda _plan: {"geo": adapter})

    assert outcome.status.value == "success", outcome.errors
    state = RunStateStore(plan.options.runs_root / outcome.run_id / "state.sqlite")
    progress = state.get_meta("discover_progress")["domains"]["geo"]
    assert progress["mode"] == "full"
    assert progress["discovered_entities"] == 2
    assert [
        state.entity_ids_for_chunk(f"geo:{index:06d}")
        for index in range(progress["chunk_count"])
    ] == [["country/USA"], ["region/NAM"]]


def test_inspect_reports_an_adapter_without_inspection(tmp_path: Path) -> None:
    stub = _make_stub_adapter()

    outcome = inspect(
        _make_plan(tmp_path),
        adapter_builder=lambda _plan: {"geo": stub},
    )

    assert outcome.domains == []
    assert len(outcome.errors) == 1
    assert outcome.errors[0].startswith("TypeError: adapter for domain 'geo'")


class _FailOnceThenSucceedAdapter(_StubAdapter):
    """Raises RuntimeError on the first fetch call, then succeeds on subsequent calls."""

    def __init__(self, domain: str, entities: dict[str, dict[str, Any]]) -> None:
        super().__init__(domain=domain, entities=entities)
        self._fetch_calls = 0

    def fetch_raw_chunk(self, domain: str, entity_ids: list[str]) -> RawChunk:
        if self._fetch_calls == 0:
            self._fetch_calls += 1
            raise RuntimeError("simulated transient failure")
        self._fetch_calls += 1
        return super().fetch_raw_chunk(domain, entity_ids)


def test_resume_with_injected_adapter_builder_succeeds_without_monkeypatch(
    tmp_path: Path,
) -> None:
    options = BuildOptions(
        build_root=tmp_path / "build",
        datapacks_root=tmp_path / "datapacks",
        reports_root=tmp_path / "reports",
        max_workers=1,
        chunk_size=1,
        max_retries=1,
        retry_base_delay_sec=0.0,
        retry_max_delay_sec=0.0,
    )
    entities: dict[str, dict[str, Any]] = {
        "country/USA": {
            "entity_type": "geo.country",
            "name": "United States",
            "parents": [],
        }
    }
    # The first fetch raises, leaving a failed build to resume.
    fail_once_stub = _FailOnceThenSucceedAdapter(domain="geo", entities=entities)

    recipe = ModuleRecipe(
        module_id="geo.world",
        domain="geo",
        include_symspell=False,
    )
    first_plan = BuildPlan(recipes=[recipe], options=options)
    first = build(first_plan, adapter_builder=lambda _plan: {"geo": fail_once_stub})
    assert first.status.value == "failed", f"expected failed, got {first.status.value}"

    # A higher retry budget lets the resume succeed.
    resume_options = options.model_copy(update={"max_retries": 3})
    resumed = resume(
        first.run_id,
        options=resume_options,
        adapter_builder=lambda _plan: {"geo": fail_once_stub},
    )

    assert resumed.status.value == "success", resumed.errors
