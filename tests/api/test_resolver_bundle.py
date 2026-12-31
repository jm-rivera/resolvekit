"""Portable catalogue integrity and replay through the public API."""

import hashlib
import json
import os
import shutil
import tempfile
import warnings

import pytest

from resolvekit import Resolver, ResolverSpec, SentinelBlocklist
from resolvekit._core.store import memory_database
from resolvekit.capabilities import (
    DefaultMatching,
    ExactMatching,
    ForDomain,
    PreferTypes,
)
from resolvekit.errors import BundleError, FingerprintError
from resolvekit.specs import Overlay, RecordSource


def _export(tmp_path):
    with (
        Resolver.from_records(
            [{"name": "Copper Finch", "sku": "C17"}],
            name="name",
            codes=["sku"],
            sentinel_blocklist=SentinelBlocklist(extra={"mystery"}),
            capabilities=[ExactMatching()],
            cache=False,
            warm=False,
        ) as base,
        base.augment(
            [{"sku": "C17", "alias": "Sunbird"}],
            link_on=["sku"],
            add_aliases="alias",
            cache=False,
        ) as original,
        original.snapshot() as snapshot,
    ):
        return snapshot.export(tmp_path / "exported"), snapshot.id


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
@pytest.mark.parametrize("umask", [0o022, 0o027])
def test_exports_and_cache_entries_follow_the_umask(tmp_path, monkeypatch, umask):
    cache = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache))
    previous = os.umask(umask)
    try:
        with (
            Resolver.from_records(
                [{"name": "Desk", "sku": "A"}], name="name", codes=["sku"]
            ) as base,
            base.augment(
                [{"sku": "A", "ref": "B"}], link_on=["sku"], add_codes=["ref"]
            ),
            Resolver.auto(domains=["geo"], warm=False),
            base.snapshot() as snapshot,
        ):
            bundle = snapshot.export(tmp_path / "bundle")
    finally:
        os.umask(previous)
    entries = {path.parent for path in cache.rglob("entities.sqlite")}
    assert len(entries) == 3
    for path in (bundle, *bundle.rglob("*"), *cache.rglob("*")):
        whole = 0o777 if path.is_dir() else 0o666
        assert path.stat().st_mode & 0o777 == whole & ~umask, path


def test_relocated_bundle_replays_offline(tmp_path, monkeypatch):
    source, expected = _export(tmp_path)
    relocated = tmp_path / "relocated"
    shutil.move(source, relocated)
    monkeypatch.setenv("RESOLVEKIT_OFFLINE", "1")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "missing"))
    with (
        warnings.catch_warnings(action="error", category=UserWarning),
        Resolver.from_bundle(relocated, strict=True) as replay,
    ):
        assert replay.fingerprint() == expected
        shutil.rmtree(relocated)
        assert replay.resolve("Sunbird", to="sku") == "C17"
        assert replay.resolve("mystery").entity_id is None
        with pytest.raises(FingerprintError):
            replay.fingerprint()


def test_a_large_bundle_is_copied_to_a_temporary_directory(tmp_path, monkeypatch):
    source, expected = _export(tmp_path)
    monkeypatch.setattr(memory_database, "_MEMORY_MAX_BYTES", 0)
    temporary = tmp_path / "temporary"
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    with pytest.raises(BundleError, match="1 MB in a writable temporary directory"):
        Resolver.from_bundle(source)
    temporary.mkdir()
    with Resolver.from_bundle(source) as replay:
        shutil.rmtree(source)
        assert replay.fingerprint() == expected
        assert replay.resolve("Sunbird", to="sku") == "C17"
    assert list(temporary.iterdir()) == []


@pytest.mark.parametrize("file", ["metadata.json", "entities.sqlite"])
def test_a_bundle_that_changes_while_it_opens_is_refused(tmp_path, monkeypatch, file):
    from resolvekit._core.catalogue import bundle

    source, _ = _export(tmp_path)
    verify = bundle._verify_pack

    def change_after(directory, *args, **kwargs):
        verified = verify(directory, *args, **kwargs)
        path = directory / file
        path.write_bytes(path.read_bytes().replace(b"Copper", b"Silver") + b" ")
        return verified

    monkeypatch.setattr(bundle, "_verify_pack", change_after)
    with pytest.raises(BundleError):
        Resolver.from_bundle(source)


def test_replays_of_the_bundled_data_give_its_answers(tmp_path, monkeypatch):
    from resolvekit._core import module_registry

    texts = ["DEM", "REP", "LIB", "GRE", "in", "caf", "who", "ec", "France", "UNICEF"]
    texts += ["Germny", "Untied Kingdm", "Atlantis"]

    def answers(resolver):
        results = [resolver.resolve(text) for text in texts]
        found = [(r.status, [c.entity_id for c in r.candidates]) for r in results]
        return [*found, resolver.entity("country/FRA")]

    with Resolver.auto(warm=False) as original, original.snapshot() as snapshot:
        expected = answers(original)
        with snapshot.open() as replay:
            assert answers(replay) == expected
        path = snapshot.export(tmp_path / "bundle")
        copy = snapshot.export(tmp_path / "copy")
    with Resolver.from_bundle(path, strict=True) as replay:
        assert answers(replay) == expected
    # The first query for a misspelt name builds the index of the dictionaries.
    with Resolver.from_bundle(copy) as replay:
        for number, dictionary in enumerate(sorted(copy.glob("*/symspell.txt"))):
            if number % 2:
                dictionary.unlink()
            else:
                dictionary.write_text("nowhere\t1\n")
        assert number
        assert answers(replay) == expected

    # A later version pins other data for the same modules.
    later = [
        (module_id, directory, entry | {"checksums": {"sqlite": "0" * 64}})
        for module_id, directory, entry in module_registry.iter_manifest_entries()
    ]
    monkeypatch.setattr(module_registry, "iter_manifest_entries", lambda: iter(later))
    with Resolver.from_bundle(path) as replay, replay.snapshot() as snapshot:
        assert answers(replay) == expected
        again = snapshot.export(tmp_path / "again")
    with Resolver.from_bundle(again) as replay:
        assert answers(replay) == expected
    # That version reads the same files as user data, which is another resolver.
    with Resolver.auto(warm=False) as unpinned:
        assert answers(unpinned) != expected
        assert unpinned.fingerprint() != snapshot.id


def test_saved_recipe_and_its_bundle_replay_the_same_selection(tmp_path):
    spec = ResolverSpec(
        sources=[RecordSource("companies", name="name", id="key", cache=False)],
        overlays=[
            Overlay("registry", link_on=["name"], add_codes=["reg"], cache=False),
            Overlay("warehouse", link_on=["reg"], add_aliases="alias", cache=False),
        ],
        capabilities=[
            DefaultMatching(),
            ForDomain("custom", [ExactMatching()]),
            PreferTypes(["fund", "company"]),
        ],
        sentinel_blocklist=SentinelBlocklist(extra={"Bluebird"}),
        warm=False,
    )
    inputs = {
        "companies": [{"key": "17", "name": "Copper Finch"}],
        "registry": [{"name": "Copper Finch", "reg": "007"}],
        "warehouse": [
            {"reg": "007", "alias": "Sunbird"},
            {"reg": "007", "alias": "Bluebird"},
        ],
    }
    restored = ResolverSpec.model_validate_json(spec.model_dump_json())
    with Resolver.from_spec(restored, inputs=inputs) as resolver:
        assert resolver.capabilities == spec.capabilities
        assert resolver.resolve("Sunbird", to="reg") == "007"
        assert resolver.resolve_id("Bluebird") is None
        with resolver.snapshot() as snapshot:
            path = snapshot.export(tmp_path / "bundle")
            expected = snapshot.id

    unblocked = restored.model_copy(update={"sentinel_blocklist": None})
    with Resolver.from_spec(unblocked, inputs=inputs) as resolver:
        assert resolver.resolve_id("Bluebird") == "custom/17"
        assert resolver.fingerprint() != expected

    with Resolver.from_bundle(path) as replay:
        assert replay.resolve_id("Bluebird") is None
        assert replay.capabilities == spec.capabilities
        assert replay.fingerprint() == expected
        assert replay.resolve("Sunbird", to="reg") == "007"
        assert replay.resolve_id("007") == "custom/17"


def test_bundle_rejects_an_unknown_capability(tmp_path):
    source, _ = _export(tmp_path)
    path = source / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest["options"]["capabilities"].append({"type": "unknown"})
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(BundleError, match=r"capabilities\.1"):
        Resolver.from_bundle(source)


def _from_other_runtime(source, part="versions", name="sqlite"):
    """Rewrite the manifest as a different runtime would have recorded it."""
    path = source / "manifest.json"
    manifest = json.loads(path.read_bytes())
    recorded = manifest["implementation"][part]
    assert name in recorded
    recorded[name] = "other"
    # The fingerprint covers the runtime, so it differs too.
    manifest["identity"] = f"sha256:{'0' * 64}"
    path.write_text(json.dumps(manifest), encoding="utf-8")


@pytest.mark.parametrize("same_runtime", [True, False])
@pytest.mark.filterwarnings("ignore:The bundle was exported:UserWarning")
def test_bundle_rejects_modified_contents_on_every_runtime(tmp_path, same_runtime):
    source, _ = _export(tmp_path)
    if not same_runtime:
        _from_other_runtime(source)
    path = source / "manifest.json"
    original = path.read_bytes()
    manifest = json.loads(original)
    manifest["options"]["max_query_length"] += 1
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(BundleError):
        Resolver.from_bundle(source)
    path.write_bytes(original)
    with (source / "0" / "entities.sqlite").open("ab") as stream:
        stream.write(b"tampered")
    with pytest.raises(BundleError, match="Checksum mismatch for sqlite"):
        Resolver.from_bundle(source)


@pytest.mark.parametrize(
    ("part", "name"),
    [("versions", "python"), ("versions", "rapidfuzz"), ("code", "custom")],
)
def test_different_runtime_warns_once_and_strict_refuses(tmp_path, part, name):
    source, expected = _export(tmp_path)
    _from_other_runtime(source, part, name)
    with (
        pytest.warns(UserWarning, match=name) as caught,
        Resolver.from_bundle(source) as replay,
    ):
        assert replay.resolve("Sunbird", to="sku") == "C17"
        assert replay.fingerprint() == expected
    assert [warning.filename for warning in caught] == [__file__]
    with pytest.raises(BundleError, match=name):
        Resolver.from_bundle(source, strict=True)


@pytest.mark.parametrize("place", ["", "0"])
def test_missing_and_unexpected_files_of_a_bundle_are_told_apart(tmp_path, place):
    source, _ = _export(tmp_path)
    removed = "0" if place == "" else "entities.sqlite"
    (source / place / removed).rename(source / place / "extra")
    with pytest.raises(BundleError, match=f"(?i)missing[^.]*: {removed}.*: extra"):
        Resolver.from_bundle(source)


def test_bundle_rejects_outside_file_even_with_updated_metadata_digest(tmp_path):
    source, _ = _export(tmp_path)
    metadata_path = source / "0" / "metadata.json"
    metadata = json.loads(metadata_path.read_bytes())
    metadata["store_file"] = "../outside.sqlite"
    changed = json.dumps(metadata).encode()
    metadata_path.write_bytes(changed)
    manifest_path = source / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["packs"][0]["metadata"] = hashlib.sha256(changed).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(BundleError, match="Invalid local data declarations"):
        Resolver.from_bundle(source)


def test_export_does_not_replace_destination_created_during_staging(
    tmp_path, monkeypatch
):
    from resolvekit._core.catalogue import bundle

    publish = bundle._publish

    def create_before_publish(source, destination):
        destination.mkdir()
        publish(source, destination)

    monkeypatch.setattr(bundle, "_publish", create_before_publish)
    with (
        Resolver.from_records(
            [{"name": "Copper Finch"}], name="name", cache=False, warm=False
        ) as base,
        base.snapshot() as snapshot,
        pytest.raises(FileExistsError),
    ):
        snapshot.export(tmp_path / "destination")
    assert list((tmp_path / "destination").iterdir()) == []
    assert not list(tmp_path.glob(".resolvekit-bundle-*"))


@pytest.mark.parametrize("version", [True, 1.0, "1", 1, 3])
def test_manifest_requires_supported_integer_version(tmp_path, version):
    source, _ = _export(tmp_path)
    path = source / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest["version"] = version
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(BundleError, match="version"):
        Resolver.from_bundle(source)


def test_a_deeply_nested_manifest_is_invalid(tmp_path):
    source, _ = _export(tmp_path)
    (source / "manifest.json").write_text("[" * 200_000, encoding="utf-8")
    with pytest.raises(BundleError):
        Resolver.from_bundle(source)


def test_import_hashes_each_private_database_once(tmp_path, monkeypatch):
    from pathlib import Path

    from resolvekit._core import sqlite_snapshot

    if not sqlite_snapshot._RELIABLE_CTIME:
        pytest.skip("This platform must recheck the digest on each generation check")
    source, expected = _export(tmp_path)
    # Force misses even for tiny bundles. A large catalogue can evict every
    # earlier entry before the final module has been verified.
    monkeypatch.setattr(sqlite_snapshot, "_VERIFIED_DIGESTS_MAX", 0)
    reads = []
    digest = hashlib.file_digest

    def counted(stream, *args, **kwargs):
        path = Path(stream.name)
        if path.name == "entities.sqlite":
            reads.append(path)
        return digest(stream, *args, **kwargs)

    monkeypatch.setattr(hashlib, "file_digest", counted)
    with Resolver.from_bundle(source) as replay:
        assert replay.fingerprint() == expected
        assert replay.resolve("Sunbird", to="sku") == "C17"
        assert len(reads) == len(set(reads)) == 2


def test_replay_rolls_back_when_warm_start_fails(tmp_path, monkeypatch):
    opened = []

    def fail(resolver):
        opened.append(resolver)
        raise RuntimeError("failed warm start")

    with (
        Resolver.from_records(
            [{"name": "Sunbird"}], name="name", cache=False
        ) as parent,
        parent.snapshot() as snapshot,
    ):
        bundle = snapshot.export(tmp_path / "bundle")
        monkeypatch.setattr(Resolver, "_start_background_warmup", fail)
        for start in [snapshot.open, lambda: Resolver.from_bundle(bundle)]:
            with pytest.raises(RuntimeError, match="failed warm start"):
                start()
            assert opened[-1]._closed
        assert parent.resolve_id("Sunbird")
    assert all(
        not directory.path.exists()
        for child in opened
        for directory in child._directories
    )


def test_custom_loader_only_receives_verified_bundle_files(tmp_path):
    class CustomResolver(Resolver):
        @classmethod
        def from_datapacks(cls, **kwargs):
            pytest.fail("A loader override could redirect unverified files")

    source, _ = _export(tmp_path)
    with (source / "0" / "entities.sqlite").open("ab") as stream:
        stream.write(b"tampered")
    with pytest.raises(BundleError, match="digest mismatch"):
        CustomResolver.from_bundle(source)


def test_integer_timeout_survives_a_bundle(tmp_path):
    with (
        Resolver.from_records(
            [{"name": "Copper Finch"}],
            name="name",
            cache=False,
            warm=False,
            default_timeout=5,
        ) as original,
        original.snapshot() as snapshot,
    ):
        path = snapshot.export(tmp_path / "exported")
    with Resolver.from_bundle(path) as replay:
        assert replay.fingerprint() == snapshot.id


def test_publish_keeps_an_existing_bundle(tmp_path):
    from resolvekit._core.catalogue import bundle

    first, second, target = (tmp_path / name for name in ("a", "b", "target"))
    for source in (first, second):
        source.mkdir()
        (source / "file").write_text(source.name)
    bundle._publish(first, target)
    with pytest.raises(FileExistsError):
        bundle._publish(second, target)
    assert (target / "file").read_text() == "a"


@pytest.mark.skipif(os.name == "nt", reason="Windows renames exclusively")
def test_publish_keeps_files_written_after_the_name_is_reserved(tmp_path, monkeypatch):
    from resolvekit._core.catalogue import bundle

    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    rename = os.rename

    def write_first(old, new):
        (target / "file").write_text("other")
        rename(old, new)

    monkeypatch.setattr(bundle.os, "rename", write_first)
    with pytest.raises(OSError):
        bundle._publish(source, target)
    assert (target / "file").read_text() == "other"
    assert source.is_dir()
