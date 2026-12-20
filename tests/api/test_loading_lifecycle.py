"""Store ownership during resolver construction and shutdown."""

import json
import sqlite3
import sys
import tempfile
from collections import Counter, defaultdict
from shutil import copytree

import pytest

from resolvekit import Resolver
from resolvekit.core.api.loading import pack_loader, paths, store_builder
from resolvekit.core.errors import IncompatibleFeatureSchemaError, UnknownOutputError
from resolvekit.core.store.sqlite import SQLiteEntityStore


@pytest.fixture
def datapack_paths(tmp_path, monkeypatch, geo_test_datapack):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    geo = copytree(geo_test_datapack, tmp_path / "geo")
    with (
        Resolver.from_records(
            [{"name": "Copper Finch", "sku": "CF17"}],
            name="name",
            codes=["sku"],
            warm=False,
        ) as base,
        base.augment(
            [{"sku": "CF17", "alias": "Sunbird"}],
            link_on=["sku"],
            add_aliases="alias",
        ) as child,
    ):
        return [
            geo,
            base._loaded_modules["custom"][0].base_path,
            child._loaded_overlays[0].base_path,
        ]


@pytest.fixture
def tracked_handles(monkeypatch, datapack_paths):
    connections = defaultdict(list)
    close_calls = Counter()
    create_connection = SQLiteEntityStore._create_connection
    close = SQLiteEntityStore.close

    def track_connection(store):
        connection = create_connection(store)
        connections[store].append(connection)
        return connection

    def track_close(store):
        if store in connections:
            close_calls[store] += 1
        close(store)

    monkeypatch.setattr(SQLiteEntityStore, "_create_connection", track_connection)
    monkeypatch.setattr(SQLiteEntityStore, "close", track_close)
    return connections, close_calls


class InjectedOpenError(Exception):
    pass


@pytest.mark.parametrize(
    ("stage", "error", "store_count"),
    [
        ("second store", InjectedOpenError, 1),
        ("feature schema", IncompatibleFeatureSchemaError, 3),
        ("overlay policy", InjectedOpenError, 3),
        ("router", InjectedOpenError, 3),
        ("runner", InjectedOpenError, 3),
        ("default output", UnknownOutputError, 3),
        ("no factories", ValueError, 3),
    ],
)
def test_failed_open_closes_each_store_once(
    datapack_paths, tracked_handles, monkeypatch, stage, error, store_count
):
    def fail(*args, **kwargs):
        raise InjectedOpenError(stage)

    default_to = None
    match = None
    if stage == "second store":
        compose = store_builder.compose_base_module_store

        def fail_second_store(*, domain, **kwargs):
            if domain == "custom":
                fail()
            return compose(domain=domain, **kwargs)

        monkeypatch.setattr(
            store_builder, "compose_base_module_store", fail_second_store
        )
        _skip_custom_factory(monkeypatch)
    elif stage == "feature schema":
        metadata_path = datapack_paths[0] / "metadata.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["feature_schema_version"] = "geo.features.v999"
        metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    elif stage == "overlay policy":
        monkeypatch.setattr(store_builder, "OverlayPolicy", fail)
    elif stage == "router":
        monkeypatch.setattr(paths, "_build_router", fail)
    elif stage == "runner":
        monkeypatch.setattr(paths, "MultiPackRunner", fail)
    elif stage == "default output":
        default_to = "no_such_code_system"
    elif stage == "no factories":
        monkeypatch.setattr(pack_loader, "get_pack_factory", lambda domain: None)
        match = "No valid packs found"

    with pytest.raises(error, match=match) as caught:
        Resolver.from_datapacks(
            datapack_paths=datapack_paths, default_to=default_to, warm=False
        )

    connections, close_calls = tracked_handles
    assert len(connections) == store_count
    for store, handles in connections.items():
        assert close_calls[store] == 1
        for handle in handles:
            with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
                handle.execute("SELECT 1")
    if sys.platform == "win32":
        for directory in datapack_paths:
            db_path = directory / "entities.sqlite"
            db_path.rename(db_path.with_suffix(".moved"))
    assert caught.value.__traceback__ is not None


def _skip_custom_factory(monkeypatch):
    get_factory = pack_loader.get_pack_factory
    monkeypatch.setattr(
        pack_loader,
        "get_pack_factory",
        lambda domain: None if domain == "custom" else get_factory(domain),
    )


@pytest.mark.parametrize("skip_custom", [False, True])
def test_open_transfers_only_the_used_stores(
    datapack_paths, tracked_handles, monkeypatch, skip_custom
):
    if skip_custom:
        _skip_custom_factory(monkeypatch)

    connections, close_calls = tracked_handles
    with Resolver.from_datapacks(datapack_paths=datapack_paths, warm=False) as resolver:
        assert len(connections) == 3
        assert resolver.entity("country/USA").canonical_name == "United States"
        if skip_custom:
            assert resolver.domains == ["geo"]
            assert {store._db_path.parent for store in close_calls} == set(
                datapack_paths[1:]
            )
        else:
            assert "Sunbird" in resolver.entity("custom/0").aliases
            assert not close_calls
    assert close_calls == Counter(dict.fromkeys(connections, 1))


@pytest.mark.parametrize("cache", [False, True])
def test_failed_augmentation_preserves_parent_and_cache_ownership(
    tmp_path, monkeypatch, cache
):
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache_dir))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    with Resolver.from_records(
        [{"name": "Copper Finch", "sku": "CF17"}],
        name="name",
        codes=["sku"],
        warm=False,
    ) as parent:
        published = set((cache_dir / "byod").iterdir())
        rows = [{"sku": "CF17", "alias": "Sunbird"}]

        def fail_router(*args, **kwargs):
            raise InjectedOpenError("child router")

        with monkeypatch.context() as patch:
            patch.setattr(paths, "_build_router", fail_router)
            with pytest.raises(InjectedOpenError, match="child router") as caught:
                parent.augment(rows, link_on=["sku"], add_aliases="alias", cache=cache)

        assert parent.resolve_id("CF17", from_system="sku") == "custom/0"
        assert not list(tmp_path.glob("resolvekit-byod-*"))
        new_packs = set((cache_dir / "byod").iterdir()) - published
        assert len(new_packs) == int(cache)
        assert caught.value.__traceback__ is not None


def test_private_pack_warms_only_after_construction_succeeds(tmp_path, monkeypatch):
    from threading import Thread

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    started = []
    start = Thread.start

    def track_start(thread):
        if thread.name == "resolvekit-warm":
            started.append(thread)
        else:
            start(thread)

    class FailedResolver(Resolver):
        def __init__(self, **options):
            super().__init__(**options)
            raise ValueError("failed after super")

    monkeypatch.setattr(Thread, "start", track_start)
    records = [{"name": "Copper Finch"}]
    with pytest.raises(ValueError, match="failed after super"):
        FailedResolver.from_records(records, name="name", cache=False)
    assert not list(tmp_path.glob("resolvekit-byod-*"))
    assert not started
    with Resolver.from_records(records, name="name", cache=False) as resolver:
        assert len(started) == 1
        with resolver.augment(records, link_on=["name"], cache=False):
            assert len(started) == 2


def test_private_overlay_validation_precedes_warmup(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    with Resolver.from_records(
        [{"name": "Copper Finch", "sku": "CF17"}], name="name", codes=["sku"]
    ) as parent:
        open_pack = Resolver.from_datapacks

        def change_overlay(**options):
            child = open_pack(**options)
            metadata = child._loaded_overlays[-1].base_path / "metadata.json"
            with metadata.open("a", encoding="utf-8") as file:
                file.write("\n")
            return child

        def unexpected_warmup(self):
            pytest.fail("Started a background reader before overlay verification")

        monkeypatch.setattr(Resolver, "from_datapacks", staticmethod(change_overlay))
        monkeypatch.setattr(Resolver, "_start_background_warmup", unexpected_warmup)
        with pytest.raises(ValueError, match="Datapack metadata changed"):
            parent.augment(
                [{"sku": "CF17", "alias": "Sunbird"}],
                link_on=["sku"],
                add_aliases="alias",
                cache=False,
            )
        assert not list(tmp_path.glob("resolvekit-byod-*"))
        assert parent.resolve_id("CF17", from_system="sku") == "custom/0"
