"""Replay and compatibility tests for hand-built verified overlay artifacts."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from pydantic import ValidationError

from resolvekit import Resolver
from resolvekit.core.datapack import NORMALIZER_VERSION, DataPackLoader
from resolvekit.core.errors import OverlayConstraintError
from resolvekit.core.overlay_loader import OverlayLoader
from resolvekit.packs.geo.build.builder import GeoDataPackBuilder
from resolvekit.shared.build.schema import SCHEMA_SQL


def _write_pack(
    directory: Path,
    module_id: str,
    rows: dict[str, str],
    **metadata_fields,
) -> Path:
    directory.mkdir()
    with closing(sqlite3.connect(directory / "entities.sqlite")) as db, db:
        db.executescript(SCHEMA_SQL)
        for entity_id, name in rows.items():
            db.execute(
                "INSERT INTO entities VALUES (?, ?, ?, ?, NULL, NULL, NULL)",
                (entity_id, "geo.country", name, name.lower()),
            )
        if metadata_fields.get("pack_type", "base") == "base" and "geo/FRA" in rows:
            db.execute("INSERT INTO codes VALUES ('geo/FRA', 'iso3', 'FRA', 'fra')")
    metadata = {
        "module_id": module_id,
        "datapack_id": module_id,
        "domain_pack_id": "geo",
        "entity_schema_version": "1.0",
        "feature_schema_version": "geo.features.v1",
        "normalizer_version": NORMALIZER_VERSION,
        "build_timestamp": "2024-01-15T10:00:00Z",
        **metadata_fields,
    }
    (directory / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    return directory


def _overlay(
    directory: Path,
    rows: dict[str, str],
    *,
    bases: tuple[Path, ...],
    parents: tuple[Path, ...] = (),
    created_ids: tuple[str, ...] = (),
) -> Path:
    loader = DataPackLoader()
    base_packs = [loader.load(path) for path in bases]
    return _write_pack(
        directory,
        directory.name,
        rows,
        pack_type="byod_overlay",
        link_keys=["iso3"],
        base_module_ids=[pack.module_id for pack in base_packs],
        allow_new_entities=True,
        byod={
            "version": 1,
            "base": [pack.content.model_dump() for pack in base_packs],
            "parents": [loader.load(path).content.model_dump() for path in parents],
            "created_ids": created_ids,
        },
    )


def _read_public(base: Path, *layers: Path) -> Resolver:
    return Resolver.from_datapacks(datapack_paths=[base, *layers], warm=False)


def _read_standalone(base: Path, *layers: Path):
    loader = DataPackLoader()
    loaded_base = loader.load(base)
    return OverlayLoader().load(
        layers[-1],
        base_modules={loaded_base.module_id: loaded_base},
        prior_overlays=[loader.load(path) for path in layers[:-1]],
    )


@pytest.fixture(params=[_read_public, _read_standalone], ids=["public", "standalone"])
def read(request):
    return request.param


def _accept(read, base: Path, *layers: Path) -> None:
    result = read(base, *layers)
    if isinstance(result, Resolver):
        result.close()


@pytest.fixture
def base(tmp_path):
    return _write_pack(tmp_path / "base", "geo.base", {"geo/FRA": "France"})


def test_replay_matrix_and_copies(tmp_path, base, read):
    a = _overlay(
        tmp_path / "a", {"geo/a": "Alpha"}, bases=(base,), created_ids=("geo/a",)
    )
    b = _overlay(
        tmp_path / "b", {"geo/b": "Beta"}, bases=(base,), created_ids=("geo/b",)
    )
    c = _overlay(tmp_path / "c", {"geo/a": "Alpha"}, bases=(base,), parents=(a,))
    d = _overlay(tmp_path / "d", {}, bases=(base,), parents=(a, b))
    base_copy = Path(shutil.copytree(base, tmp_path / "copy"))
    a_copy = Path(shutil.copytree(a, tmp_path / "a-copy"))

    for layers in ((a, b), (b, a), (a, c), (a, c, b), (a_copy, c), (a, b, d)):
        _accept(read, base_copy, *layers)
    for layers in ((c,), (c, a), (a, b, c), (b, a, d)):
        with pytest.raises(OverlayConstraintError, match="parent"):
            read(base, *layers)
    with pytest.raises(OverlayConstraintError, match="uplicate"):
        read(base, a, b, a_copy)


def test_same_size_and_time_replacement_changes_base_identity(tmp_path, base, read):
    layer = _overlay(tmp_path / "a", {"geo/FRA": "France"}, bases=(base,))
    db_path = base / "entities.sqlite"
    original = db_path.stat()
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE entities SET canonical_name = 'Brasil'")
    os.utime(db_path, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert db_path.stat().st_size == original.st_size
    assert db_path.stat().st_mtime_ns == original.st_mtime_ns

    with pytest.raises(OverlayConstraintError, match="base"):
        read(base, layer)


def test_loaded_base_order_is_part_of_verified_ancestry(tmp_path, base):
    second = _write_pack(tmp_path / "second", "geo.second", {"geo/DEU": "Germany"})
    layer = _overlay(tmp_path / "a", {}, bases=(base, second))
    with _read_public(base, second, layer):
        pass
    with pytest.raises(OverlayConstraintError, match="base"):
        _read_public(second, base, layer)


def test_standalone_base_mapping_must_match_loaded_module_ids(tmp_path, base):
    second = _write_pack(tmp_path / "second", "geo.second", {"geo/DEU": "Germany"})
    layer = _overlay(tmp_path / "a", {}, bases=(base, second))
    loader = DataPackLoader()
    with pytest.raises(OverlayConstraintError, match="base module mapping"):
        OverlayLoader().load(
            layer,
            base_modules={
                "geo.second": loader.load(base),
                "geo.base": loader.load(second),
            },
        )


def test_mint_must_not_shadow_entity_in_another_selected_domain(tmp_path, base):
    other_domain = _write_pack(
        tmp_path / "other",
        "org.other",
        {"geo/x": "Existing"},
        domain_pack_id="org",
        feature_schema_version="org.features.v1",
    )
    layer = _overlay(
        tmp_path / "a", {"geo/x": "Alpha"}, bases=(base,), created_ids=("geo/x",)
    )
    with pytest.raises(OverlayConstraintError, match="geo/x"):
        _read_public(other_domain, base, layer)


@pytest.mark.parametrize("reverse", [False, True])
def test_sibling_mint_conflict(tmp_path, base, read, reverse):
    a = _overlay(
        tmp_path / "a", {"geo/x": "Alpha"}, bases=(base,), created_ids=("geo/x",)
    )
    b = _overlay(
        tmp_path / "b", {"geo/x": "Beta"}, bases=(base,), created_ids=("geo/x",)
    )
    layers = (b, a) if reverse else (a, b)
    with pytest.raises(OverlayConstraintError, match="geo/x"):
        read(base, *layers)


def test_enrichment_must_come_from_declared_scope(tmp_path, base, read):
    a = _overlay(
        tmp_path / "a", {"geo/x": "Alpha"}, bases=(base,), created_ids=("geo/x",)
    )
    b = _overlay(tmp_path / "b", {"geo/x": "Beta"}, bases=(base,))
    for layers in ((b,), (a, b)):
        with pytest.raises(OverlayConstraintError, match="geo/x"):
            read(base, *layers)


def test_claim_must_have_a_row(tmp_path, base, read):
    layer = _overlay(tmp_path / "a", {}, bases=(base,), created_ids=("geo/x",))
    with pytest.raises(OverlayConstraintError, match="geo/x"):
        read(base, layer)


def test_overlay_code_cannot_write_an_undeclared_owner(tmp_path, base, read):
    layer = _overlay(tmp_path / "a", {}, bases=(base,))
    with closing(sqlite3.connect(layer / "entities.sqlite")) as db, db:
        db.execute("INSERT INTO codes VALUES ('geo/FRA', 'iso2', 'FR', 'fr')")
    with pytest.raises(OverlayConstraintError, match="geo/FRA"):
        read(base, layer)


def test_overlay_cannot_contain_duplicate_entity_rows(tmp_path, base, read):
    layer = _overlay(
        tmp_path / "a", {"geo/x": "Alpha"}, bases=(base,), created_ids=("geo/x",)
    )
    with closing(sqlite3.connect(layer / "entities.sqlite")) as db, db:
        db.executescript(
            "CREATE TABLE rows_without_key AS SELECT * FROM entities;"
            "DROP TABLE entities;"
            "ALTER TABLE rows_without_key RENAME TO entities;"
            "INSERT INTO entities SELECT * FROM entities;"
        )
    with pytest.raises(OverlayConstraintError, match="duplicate entity ID 'geo/x'"):
        read(base, layer)


def test_verified_enrichment_cannot_add_a_canonical_name_row(tmp_path, base, read):
    layer = _overlay(tmp_path / "a", {"geo/FRA": "France"}, bases=(base,))
    with closing(sqlite3.connect(layer / "entities.sqlite")) as db, db:
        db.execute(
            "INSERT INTO names(entity_id, name_kind, value, value_norm) "
            "VALUES ('geo/FRA', 'canonical', 'Somewhere', 'somewhere')"
        )
    with pytest.raises(OverlayConstraintError, match="canonical name row"):
        read(base, layer)


@pytest.mark.parametrize("permissive", [False, True])
def test_generic_ownership_conflicts_depend_on_visibility(
    tmp_path, base, read, permissive
):
    layer = _overlay(
        tmp_path / "a", {"geo/x": "Alpha"}, bases=(base,), created_ids=("geo/x",)
    )
    generic = _write_pack(
        tmp_path / "generic",
        "geo.generic",
        {"geo/x": "Generic"},
        pack_type="overlay",
        base_module_ids=["geo.base"],
        link_keys=["iso3"],
        allow_new_entities=permissive,
    )
    for layers in ((layer, generic), (generic, layer)):
        if permissive:
            with pytest.raises(OverlayConstraintError, match="geo/x"):
                read(base, *layers)
        else:
            _accept(read, base, *layers)


def test_verified_enrichment_preserves_current_canonical_name(tmp_path, base):
    generic = _write_pack(
        tmp_path / "generic",
        "geo.generic",
        {"geo/FRA": "French Republic"},
        pack_type="overlay",
        base_module_ids=["geo.base"],
        link_keys=["iso3"],
    )
    layer = _overlay(tmp_path / "a", {"geo/FRA": "France"}, bases=(base,))
    with _read_public(base, generic, layer) as resolver:
        entity = resolver.entity("geo/FRA")
        assert entity is not None
        assert entity.canonical_name == "French Republic"
        store = resolver._runner.store_for_domain("geo")
        assert store.bulk_get_entities(["geo/FRA"])["geo/FRA"].canonical_name == (
            "French Republic"
        )


def test_verified_marker_requires_metadata(tmp_path, base, read):
    layer = _write_pack(
        tmp_path / "a",
        "geo.a",
        {},
        pack_type="byod_overlay",
        base_module_ids=["geo.base"],
        link_keys=["iso3"],
    )
    with pytest.raises(ValidationError, match=r"byod.*metadata"):
        read(base, layer)


@pytest.mark.parametrize("version", [True, 2])
def test_verified_metadata_requires_supported_integer_version(
    tmp_path, base, read, version
):
    layer = _overlay(tmp_path / "a", {}, bases=(base,))
    path = layer / "metadata.json"
    metadata = json.loads(path.read_text(encoding="utf-8"))
    metadata["byod"]["version"] = version
    path.write_text(json.dumps(metadata), encoding="utf-8")
    with pytest.raises(ValidationError, match=r"byod\.version"):
        read(base, layer)


@pytest.mark.parametrize("permissive", [False, True])
def test_legacy_and_generic_layers_keep_reading(
    tmp_path, base, caplog, read, permissive
):
    generic = _write_pack(
        tmp_path / "generic",
        "geo.generic",
        {"geo/FRA": "France"},
        pack_type="overlay",
        base_module_ids=["geo.base"],
        link_keys=["iso3"],
    )
    legacy = _write_pack(
        tmp_path / "legacy",
        "geo-byod-0123456789ab",
        {"geo/FRA": "France"},
        pack_type="overlay",
        base_module_ids=["geo.base"],
        link_keys=["iso3"],
        allow_new_entities=permissive,
        source_datasets=["geo"],
    )
    _accept(read, base, generic, legacy)
    assert "Unverified legacy BYOD" in caplog.text
    assert "geo.generic" not in caplog.text


def test_builder_actions_preserve_lookup_status_and_ignore_id_equality(tmp_path, base):
    builder = GeoDataPackBuilder(output_dir=tmp_path / "build")
    builder.create_database()
    builder.set_base_modules([base])
    try:
        linked = builder.link_and_add(
            codes={"iso3": "FRA"}, link_keys=["iso3"], mint_entity_id="geo/FRA"
        )
        minted = builder.link_and_add(
            codes={"iso3": "ZZZ"},
            canonical_name="Example",
            link_keys=["iso3"],
            on_miss="mint",
            mint_entity_id="geo/example",
        )
        skipped = builder.link_and_add(codes={"iso3": "ZZZ"}, link_keys=["iso3"])
    finally:
        builder.close()
    assert (linked.status, linked.action, linked.entity_id) == (
        "linked",
        "link",
        "geo/FRA",
    )
    assert (minted.status, minted.action, minted.entity_id) == (
        "linked",
        "mint",
        "geo/example",
    )
    assert (skipped.status, skipped.action, skipped.entity_id) == (
        "not_found",
        "skip",
        None,
    )
