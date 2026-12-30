"""Snapshots retain data and independent resolver lifetimes."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from resolvekit import Resolver
from resolvekit.errors import ResolverClosedError


def test_snapshot_outlives_temporary_base_and_overlay():
    with (
        Resolver.from_records(
            [{"name": "Copper Finch", "sku": "C17"}],
            name="name",
            codes=["sku"],
            cache=False,
            warm=False,
        ) as base,
        base.augment(
            [{"sku": "C17", "alias": "Sunbird"}],
            link_on=["sku"],
            add_aliases="alias",
            cache=False,
        ) as original,
    ):
        snapshot = original.snapshot()
        original_paths = [pack.load_path for pack in original._selection.packs]
        expected = original.fingerprint()
    assert all(not path.exists() for path in original_paths)

    with snapshot:
        assert snapshot.id == expected
        assert snapshot.size_bytes > 0
        first = snapshot.open()
        with snapshot.open() as second:
            assert first.fingerprint() == second.fingerprint() == expected
            assert second.resolve_id("Sunbird") == "custom/0"
            assert first.info.cache and first.info.cache.currsize == 0
        retained_paths = [pack.load_path for pack in first._selection.packs]

    assert all(path.exists() for path in retained_paths)
    with pytest.raises(ResolverClosedError):
        snapshot.open()
    with first:
        assert first.resolve_id("Sunbird") == "custom/0"
    assert all(not path.exists() for path in retained_paths)
    for use_closed in (first.snapshot, first.fingerprint):
        with pytest.raises(ResolverClosedError):
            use_closed()


def test_concurrent_snapshot_opens_get_independent_stores():
    with Resolver.from_records(
        [{"name": "Copper Finch"}], name="name", cache=False, warm=False
    ) as original:
        snapshot = original.snapshot()
    with snapshot, ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(snapshot.open) for _ in range(2)]
        with (
            futures[0].result(timeout=5) as first,
            futures[1].result(timeout=5) as second,
        ):
            assert first._runner.store_for_domain(
                "custom"
            ) is not second._runner.store_for_domain("custom")
            assert first.resolve_id("Copper Finch") == second.resolve_id("Copper Finch")


def test_inherited_snapshot_does_not_acquire_parent_locks(monkeypatch):
    from resolvekit._core.catalogue import snapshot as snapshot_module

    class InheritedLock:
        def __enter__(self):
            raise AssertionError(
                "inherited snapshot attempted to acquire its parent lock"
            )

    with Resolver.from_records(
        [{"name": "Copper Finch"}], name="name", cache=False, warm=False
    ) as original:
        snapshot = original.snapshot()
    with snapshot, monkeypatch.context() as patch:
        patch.setattr(snapshot, "_lock", InheritedLock())
        patch.setattr(snapshot_module.os, "getpid", lambda: snapshot._pid + 1)
        with pytest.raises(RuntimeError, match="after fork"):
            snapshot.open()
        # Simulate the fork's separate finalizer bookkeeping.
        original_finalizer = snapshot._release
        patch.setattr(snapshot, "_release", _InheritedFinalizer())
        snapshot.close()
        assert snapshot._release.detached
        patch.setattr(snapshot, "_release", original_finalizer)


class _InheritedFinalizer:
    detached = False

    def detach(self):
        self.detached = True


def test_snapshot_capture_and_open_do_not_consult_installed_manifest(monkeypatch):
    def fail_discovery():
        raise AssertionError("retained inputs must use only explicit metadata")

    with Resolver.from_records(
        [{"name": "Copper Finch"}], name="name", cache=False, warm=False
    ) as original:
        monkeypatch.setattr(
            "resolvekit._core.module_registry.get_canonical_manifest_paths",
            fail_discovery,
        )
        with original.snapshot() as snapshot, snapshot.open() as replay:
            assert replay.fingerprint() == snapshot.id


def test_snapshot_compiled_store_lives_under_retained_lease(tmp_path, monkeypatch):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "ambient-cache"))
    with (
        Resolver.from_records(
            [{"name": "Copper Finch"}],
            name="name",
            namespace="birds",
            cache=False,
            warm=False,
        ) as birds,
        Resolver.from_records(
            [{"name": "Paper Wasp"}],
            name="name",
            namespace="insects",
            cache=False,
            warm=False,
        ) as insects,
        Resolver.from_datapacks(
            datapack_paths=[
                birds._selection.bases[0].load_path,
                insects._selection.bases[0].load_path,
            ],
            warm=False,
        ) as combined,
        combined.snapshot() as snapshot,
    ):
        replay = snapshot.open()
        copied = replay._opened.readers[0]._snapshot.path
        # macOS and Windows temporary paths can be links or short names.
        assert copied.resolve().is_relative_to(snapshot._directory.path.resolve())
        assert replay.fingerprint() == snapshot.id
    with replay:
        assert copied.is_file()
        assert replay.resolve_id("Paper Wasp") == "insects/0"
    assert not copied.exists()


def test_snapshot_retains_artifacts_its_plan_does_not_use(geo_test_datapack, tmp_path):
    import json
    import shutil

    from resolvekit.capabilities import DefaultMatching, ExactMatching

    pack = shutil.copytree(geo_test_datapack, tmp_path / "pack")
    metadata_path = pack / "metadata.json"
    metadata = json.loads(metadata_path.read_text())
    (pack / "spelling.txt").write_text("france\t100\n")
    metadata["artifacts"] = {"symspell": "spelling.txt"}
    metadata_path.write_text(json.dumps(metadata))
    with (
        Resolver.from_datapacks(
            datapack_paths=[pack],
            capabilities=[ExactMatching()],
            warm=False,
        ) as exact,
        exact.snapshot() as snapshot,
        snapshot.open() as replay,
        replay.variant(capabilities=[DefaultMatching()]) as fuzzy,
    ):
        assert replay.fingerprint() == snapshot.id
        assert [use.role for use in fuzzy._opened.artifact_uses] == ["symspell"]
