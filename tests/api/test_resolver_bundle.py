"""Portable catalogue integrity and replay through the public API."""

import hashlib
import json
import os
import shutil
import warnings

import pytest

from resolvekit import Resolver, ResolverSpec, SentinelBlocklist
from resolvekit.capabilities import (
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    PreferTypes,
)
from resolvekit.core.catalogue.identity import canonical_json
from resolvekit.errors import BundleError, ResolvekitWarning
from resolvekit.specs import Overlay, RecordSource


def _export(tmp_path):
    with (
        Resolver.from_records(
            [{"name": "Copper Finch", "sku": "C17"}],
            name="name",
            codes=["sku"],
            default_to="sku",
            sentinel_blocklist=SentinelBlocklist(extra={"mystery"}),
            capabilities=[ExactMatching(), ConfidenceThreshold(0)],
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


def test_relocated_bundle_replays_offline(tmp_path, monkeypatch):
    source, expected = _export(tmp_path)
    relocated = tmp_path / "relocated"
    shutil.move(source, relocated)
    monkeypatch.setenv("RESOLVEKIT_OFFLINE", "1")
    with (
        warnings.catch_warnings(action="error", category=UserWarning),
        Resolver.from_bundle(relocated, strict=True) as replay,
    ):
        shutil.rmtree(relocated)
        assert replay.fingerprint() == expected
        assert replay.resolve("Sunbird") == "C17"
        assert replay.resolve("mystery", as_result=True).entity_id is None


def test_saved_recipe_and_its_bundle_replay_the_same_selection(tmp_path):
    spec = ResolverSpec(
        records=RecordSource("companies", name="name", id="key", cache=False),
        overlays=[
            Overlay("registry", link_on=["name"], add_codes=["reg"], cache=False),
            Overlay("warehouse", link_on=["reg"], add_aliases="alias", cache=False),
        ],
        capabilities=[
            DefaultMatching(),
            ForDomain("custom", [ConfidenceThreshold(0.8)]),
            PreferTypes(["fund", "company"]),
        ],
        default_to="reg",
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
        assert resolver.resolve("Sunbird") == "007"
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
        assert replay.resolve("Sunbird") == "007"
        assert replay.resolve_id("007") == "custom/17"


def test_bundle_rejects_an_unknown_capability(tmp_path):
    source, _ = _export(tmp_path)
    path = source / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest["options"]["capabilities"].append({"type": "unknown"})
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(BundleError, match=r"capabilities\.2"):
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
        assert replay.resolve("Sunbird") == "C17"
        assert replay.fingerprint() == expected
    assert [warning.filename for warning in caught] == [__file__]
    with pytest.raises(BundleError, match=name):
        Resolver.from_bundle(source, strict=True)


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
    from resolvekit.core.catalogue import bundle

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


def _as_first_format(manifest):
    """Rewrite a manifest as version 1, the format before the options digest."""
    versions = dict(manifest["implementation"]["versions"])
    name, number = versions.pop("python").split()
    del manifest["options_digest"]
    manifest["version"] = 1
    manifest["implementation"] = {
        "source": "0" * 64,
        "python": [name, *map(int, number.split("."))],
        "sqlite": versions.pop("sqlite"),
        "unicode": versions.pop("unicode"),
        "packages": versions,
        "parse_denylist": "1" * 64,
        "parse_spelling_exclusions": "2" * 64,
    }
    for entry in manifest["options"]["capabilities"]:
        entry["version"] = 1


def test_first_bundle_format_still_opens(tmp_path):
    source, _ = _export(tmp_path)
    path = source / "manifest.json"
    manifest = json.loads(path.read_bytes())
    _as_first_format(manifest)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.warns(ResolvekitWarning, match="different runtime") as caught:
        replay = Resolver.from_bundle(source)
    assert len(caught) == 1
    with replay:
        assert replay.resolve("Sunbird") == "C17"
        assert replay.capabilities == (ExactMatching(), ConfidenceThreshold(0))
    with pytest.raises(BundleError, match="different runtime"):
        Resolver.from_bundle(source, strict=True)

    manifest["options"]["capabilities"] = [{"type": "source", "version": 1, "id": "x"}]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(BundleError, match="SourceCapability"):
        Resolver.from_bundle(source)


def test_bundle_with_a_threshold_field_still_opens(tmp_path):
    with (
        Resolver.from_records(
            [{"name": "Copper Finch"}],
            name="name",
            capabilities=[DefaultMatching(), ConfidenceThreshold(0.25)],
            cache=False,
            warm=False,
        ) as original,
        original.snapshot() as snapshot,
    ):
        source = snapshot.export(tmp_path / "exported")
    path = source / "manifest.json"
    manifest = json.loads(path.read_bytes())
    # A development-version manifest keeps the threshold outside the capabilities.
    manifest["options"].update(capabilities=None, confidence_threshold=0.25)
    manifest["options_digest"] = hashlib.sha256(
        canonical_json(manifest["options"])
    ).hexdigest()
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with Resolver.from_bundle(source) as replay:
        assert replay.capabilities == (DefaultMatching(), ConfidenceThreshold(0.25))


def test_import_hashes_each_private_database_once(tmp_path, monkeypatch):
    from pathlib import Path

    from resolvekit.core import sqlite_snapshot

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
        assert replay.resolve("Sunbird") == "C17"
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
    from resolvekit.core.catalogue import bundle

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
    from resolvekit.core.catalogue import bundle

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
