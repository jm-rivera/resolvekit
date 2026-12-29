"""Tests for the DatasetSpec registry."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from benchmarks import build
from benchmarks.build import (
    DATASET_SPECS,
    BuildRecord,
    DatasetSpec,
    build_all,
    build_dataset,
)
from benchmarks.build.spec import DATASET_NAMES


def test_dataset_specs_covers_all_known_names() -> None:
    for name in DATASET_NAMES:
        assert name in DATASET_SPECS, f"DATASET_SPECS missing entry for {name!r}"


def test_known_names_covers_all_specs() -> None:
    assert set(DATASET_SPECS) == set(DATASET_NAMES), (
        f"DATASET_SPECS keys {sorted(DATASET_SPECS)} do not match "
        f"DATASET_NAMES {sorted(DATASET_NAMES)}"
    )


def test_dataset_specs_all_values_are_datasetspec() -> None:
    for name, spec in DATASET_SPECS.items():
        assert isinstance(spec, DatasetSpec), (
            f"DATASET_SPECS[{name!r}] is {type(spec)!r}, expected DatasetSpec"
        )
        assert spec.name == name, (
            f"DatasetSpec.name {spec.name!r} does not match its registry key {name!r}"
        )


def test_org_v1_not_in_registry() -> None:
    assert "org_v1" not in DATASET_SPECS
    assert "org_v1" not in DATASET_NAMES


def test_eval_geo_has_eval_flag() -> None:
    spec = DATASET_SPECS["eval_geo"]
    assert spec.eval is True


def test_eval_org_has_eval_flag() -> None:
    spec = DATASET_SPECS["eval_org"]
    assert spec.eval is True


def test_geo_countries_en_has_source_limits() -> None:
    spec = DATASET_SPECS["geo_countries_en"]
    assert spec.source_limits is not None
    assert "cldr" in spec.source_limits
    assert "geonames" in spec.source_limits
    assert "wikidata" in spec.source_limits
    assert "synthetic" in spec.source_limits


def test_geo_countries_multilingual_has_source_limits() -> None:
    spec = DATASET_SPECS["geo_countries_multilingual"]
    assert spec.source_limits is not None
    assert "cldr" in spec.source_limits
    assert "geonames" in spec.source_limits
    assert "wikidata" in spec.source_limits


def test_buildable_datasets_have_build_fn() -> None:
    """Each spec either has a callable build_fn or documents why it has none.

    ``build_fn=None`` is allowed only for specs that are committed as eval sets
    (``notes``) or require an unavailable pack (``requires_pack``). Every other
    dataset must be rebuildable.
    """
    for name, spec in DATASET_SPECS.items():
        if spec.build_fn is None:
            assert spec.requires_pack is not None or spec.notes is not None, (
                f"DATASET_SPECS[{name!r}] has no build_fn and no documented "
                f"reason (set requires_pack or notes)"
            )
            continue
        assert callable(spec.build_fn), (
            f"DATASET_SPECS[{name!r}].build_fn is not callable"
        )


def test_build_dataset_unknown_name_raises_value_error() -> None:
    with pytest.raises(ValueError, match="Unknown dataset"):
        build_dataset(name="nonexistent_v99")


@pytest.mark.parametrize("dataset", ["geo_countries_en", "no_match"])
def test_source_without_rows_stops_the_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dataset: str
) -> None:
    monkeypatch.setattr(build.no_match, "build", lambda **_: [])
    monkeypatch.setattr(
        build, "_MONO_SOURCES", (("cldr", lambda _store, _seed: [], {}),)
    )
    # The stubbed sources do not read the store.
    store = object()

    with pytest.raises(ValueError):
        build_dataset(name=dataset, data_dir=tmp_path, store=store)  # type: ignore[arg-type]
    assert list(tmp_path.iterdir()) == []


def test_build_all_keeps_the_old_files_when_a_dataset_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    built: list[str] = []

    def build_one(*, name: str, data_dir: Path, **_: object) -> tuple[list, object]:
        if built:
            raise ConnectionError("source is down")
        built.append(name)
        (data_dir / f"{name}.parquet").write_text("new")
        return [], object()

    monkeypatch.setattr(build, "_default_store", object)
    monkeypatch.setattr(build, "build_dataset", build_one)
    first = next(name for name in DATASET_NAMES if DATASET_SPECS[name].build_fn)
    old = {data_dir / f"{first}.parquet", data_dir / "provenance.json"}
    for path in old:
        path.write_text("old")

    with pytest.raises(ConnectionError):
        build_all(data_dir=data_dir)

    assert built == [first]
    assert set(data_dir.iterdir()) == old
    assert {path.read_text() for path in old} == {"old"}
    assert list(tmp_path.iterdir()) == [data_dir]


def test_build_all_replaces_the_datasets_and_the_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def build_one(*, name: str, data_dir: Path, **_: object) -> tuple[list, object]:
        (data_dir / f"{name}.parquet").write_text("new")
        return [], BuildRecord(dataset=name, row_count=1, sources=(), seed=1)

    monkeypatch.setattr(build, "_default_store", object)
    monkeypatch.setattr(build, "build_dataset", build_one)
    curated = tmp_path / "eval_geo.parquet"
    curated.write_text("curated")

    build_all(data_dir=tmp_path)

    names = {name for name in DATASET_NAMES if DATASET_SPECS[name].build_fn}
    for name in names:
        assert (tmp_path / f"{name}.parquet").read_text() == "new"
    provenance = json.loads((tmp_path / "provenance.json").read_text())
    assert set(provenance["datasets"]) == names
    assert curated.read_text() == "curated"
