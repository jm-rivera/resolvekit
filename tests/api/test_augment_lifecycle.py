"""Public augmentation, runtime policy and saved-pack lifecycle."""

from contextlib import ExitStack

import pytest

from resolvekit import Resolver, SentinelBlocklist


@pytest.mark.parametrize("close_parent_first", [False, True])
def test_augmented_resolver_preserves_settings_with_independent_handles(
    tmp_path, monkeypatch, close_parent_first
):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    with ExitStack() as stack:
        parent = stack.enter_context(
            Resolver.from_records(
                [{"key": "A", "title": "Copper Finch", "sku": "CF17"}],
                id="key",
                name="title",
                codes=["sku"],
                cache_size=11,
                default_to="sku",
                on_missing="raise",
                warm=False,
                trace=True,
                sentinel_blocklist=SentinelBlocklist(extra={"Sunbird"}),
            )
        )
        assert parent.resolve("Copper Finch") == "CF17"
        child = stack.enter_context(
            parent.augment(
                [{"sku": "CF17", "alias": "Sunbird"}],
                link_on=["sku"],
                add_aliases="alias",
            )
        )
        assert child.info.cache.maxsize == 11
        assert child.info.cache.currsize == 0
        assert child._runner.trace_sink is not parent._runner.trace_sink
        assert type(child._runner.trace_sink) is type(parent._runner.trace_sink)
        assert child.resolve("Sunbird", as_result=True).entity_id is None
        assert child.resolve("Copper Finch") == "CF17"
        assert child.entity("custom/A").canonical_name == "Copper Finch"
        assert "Sunbird" in child.entity("custom/A").aliases
        assert "Sunbird" not in parent.entity("custom/A").aliases
        if close_parent_first:
            parent.close()
            assert child.entity("custom/A").iso3 is None
            assert child.resolve("CF17", from_system="sku") == "CF17"
        else:
            child.close()
            assert parent.entity("custom/A").canonical_name == "Copper Finch"


def test_reopen_chained_augmentation_without_runtime_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    with (
        Resolver.from_records(
            [{"key": "A", "title": "Copper Finch", "sku": "CF17"}],
            id="key",
            name="title",
            codes=["sku"],
            default_to="sku",
            cache_size=0,
            warm=False,
        ) as parent,
        parent.augment(
            [{"sku": "CF17", "inventory": "X123"}],
            link_on=["sku"],
            add_codes=["inventory"],
        ) as first,
        first.augment(
            [{"inventory": "X123", "label": "Sunbird"}],
            link_on=["inventory"],
            add_aliases="label",
        ) as second,
    ):
        assert second.info.cache is None
        assert second.resolve("Sunbird") == "CF17"
        paths = [
            p.base_path
            for p in [*second._loaded_modules["custom"], *second._loaded_overlays]
        ]
    with Resolver.from_datapacks(datapack_paths=paths, warm=False) as fresh:
        assert fresh.resolve("Sunbird").entity_id == "custom/A"
        assert (
            fresh.resolve("X123", from_system="inventory", to="name") == "Copper Finch"
        )


def test_enrichment_of_a_prior_mint_survives_parent_close(tmp_path, monkeypatch):
    from resolvekit.core.explain import MemoryTraceSink

    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    trace = MemoryTraceSink()
    with ExitStack() as stack:
        base = stack.enter_context(
            Resolver.from_records(
                [{"name": "Copper Finch", "sku": "CF17"}],
                name="name",
                codes=["sku"],
                warm=False,
                cache=False,
                trace=trace,
            )
        )
        first = stack.enter_context(
            base.augment(
                [{"sku": "ZZ9", "label": "Snowcap"}],
                link_on=["sku"],
                add_aliases="label",
                on_miss="mint",
                cache=False,
            )
        )
        minted = first.resolve_id("ZZ9", from_system="sku")
        assert minted and minted != "custom/0"
        child = stack.enter_context(
            first.augment(
                [{"sku": "ZZ9", "inventory": "X123"}],
                link_on=["sku"],
                add_codes=["inventory"],
                on_miss="skip",
                cache=False,
            )
        )
        assert child._runner.trace_sink is trace
        base.close()
        first.close()
        assert child.resolve_id("X123", from_system="inventory") == minted
        paths = [
            p.base_path
            for p in [*child._loaded_modules["custom"], *child._loaded_overlays]
        ]
        reopened = stack.enter_context(
            Resolver.from_datapacks(datapack_paths=paths, warm=False)
        )
        assert reopened.resolve_id("X123", from_system="inventory") == minted
        assert reopened.entity(minted).canonical_name == "Snowcap"


def test_published_output_replaced_before_reopen(tmp_path, monkeypatch):
    from shutil import copyfile

    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    with Resolver.from_records(
        [{"name": "Copper Finch", "sku": "CF17"}],
        name="name",
        codes=["sku"],
        warm=False,
    ) as base:
        with base.augment(
            [{"sku": "CF17", "label": "Wrong"}], link_on=["sku"], add_aliases="label"
        ) as other:
            other_path = other._loaded_overlays[0].base_path
        reopen = base._open_augmented

        def replace(prep):
            for file in ("metadata.json", "entities.sqlite"):
                copyfile(other_path / file, prep.outcome.pack_dir / file)
            return reopen(prep)

        monkeypatch.setattr(base, "_open_augmented", replace)
        with pytest.raises(ValueError, match="changed"):
            base.augment(
                [{"sku": "CF17", "label": "Right"}],
                link_on=["sku"],
                add_aliases="label",
            )
        assert base.resolve_id("Wrong") is None


def test_legacy_overlay_migration_requires_original_rows(tmp_path, monkeypatch, caplog):
    import json
    from shutil import copytree

    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    rows = [{"sku": "CF17", "tag": "Local-17"}]
    with Resolver.from_records(
        [{"name": "Copper Finch", "sku": "CF17"}],
        name="name",
        codes=["sku"],
        warm=False,
    ) as base:
        base_dir = base._loaded_modules["custom"][0].base_path
        with base.augment(
            rows, link_on=["sku"], add_codes=["tag"], cache=False
        ) as fixture:
            legacy = copytree(
                fixture._loaded_overlays[0].base_path, tmp_path / "legacy"
            )

        metadata_path = legacy / "metadata.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        del metadata["byod"]
        metadata.update(
            pack_type="overlay",
            module_id="custom-byod-abcdef123456",
            datapack_id="custom-byod-abcdef123456",
        )
        metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
        saved = metadata_path.read_bytes()
        with Resolver.from_datapacks(
            datapack_paths=[base_dir, legacy], warm=False
        ) as old:
            assert "Unverified legacy BYOD" in caplog.text
            assert old.resolve_id("Local-17", from_system="tag") == "custom/0"
            with pytest.raises(ValueError, match="Unverified legacy BYOD"):
                old.augment(rows, link_on=["sku"], add_codes=["tag"])
        with base.augment(rows, link_on=["sku"], add_codes=["tag"]) as rebuilt:
            assert rebuilt._loaded_overlays[0].metadata.byod is not None
            assert rebuilt.resolve_id("Local-17", from_system="tag") == "custom/0"
        assert metadata_path.read_bytes() == saved


def test_failed_standalone_open_discards_private_pack(tmp_path, monkeypatch):
    import tempfile

    from resolvekit.core.errors import UnknownOutputError

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with pytest.raises(UnknownOutputError):
        Resolver.from_records(
            [{"name": "Finch"}],
            name="name",
            cache=False,
            default_to="no_such_code_system",
            warm=False,
        )
    assert not list(tmp_path.glob("resolvekit-byod-*"))


@pytest.mark.parametrize("replace_origin", [False, True])
def test_augment_reopens_remote_origin_and_uses_effective_artifacts(
    tmp_path, monkeypatch, replace_origin
):
    from hashlib import sha256
    from shutil import copyfile

    from resolvekit.core import module_registry
    from resolvekit.core.api.loading import pack_loader
    from resolvekit.core.datapack import DataPackMetadata
    from resolvekit.packs.custom.pack import GenericPack

    cache = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache))
    monkeypatch.setenv("RESOLVEKIT_OFFLINE", "1")
    origin = tmp_path / "installed"
    origin.mkdir()
    with Resolver.from_records(
        [{"name": "Copper Finch", "sku": "CF17"}],
        name="name",
        codes=["sku"],
        cache=False,
        warm=False,
    ) as fixture:
        pack = fixture._loaded_modules["custom"][0]
        effective = cache / pack.module_id
        effective.mkdir(parents=True)
        copyfile(pack.db_path, effective / pack.db_path.name)
        metadata = pack.metadata.model_dump()

    metadata["artifacts"] = {"symspell": "current.txt", "model": "current.json"}
    DataPackMetadata.model_validate(metadata).to_file(origin / "metadata.json")
    stale_metadata = DataPackMetadata.model_validate(
        {**metadata, "artifacts": {"symspell": "old.txt", "model": "old.json"}}
    )
    stale_metadata.to_file(effective / "metadata.json")
    remote_artifacts = {}
    for kind, filename in {
        "sqlite": pack.db_path.name,
        **metadata["artifacts"],
    }.items():
        artifact = effective / filename
        if kind != "sqlite":
            artifact.write_text("test artifact", encoding="utf-8")
        digest = sha256(artifact.read_bytes()).hexdigest()
        remote_artifacts[kind] = {
            "url": f"https://example.invalid/{filename}.gz",
            "sha256": digest,
            "gz_sha256": digest,
        }
    entry = {
        "module_id": pack.module_id,
        "domain": "custom",
        "distribution": "remote",
        "remote_artifacts": remote_artifacts,
    }
    monkeypatch.setattr(
        module_registry,
        "iter_manifest_entries",
        lambda: ((pack.module_id, origin, entry),),
    )

    factory_calls = []

    class RecordingPack(GenericPack):
        def __init__(self, *, symspell_dict_path, model_path):
            factory_calls.append((symspell_dict_path, model_path))
            super().__init__()

    monkeypatch.setattr(pack_loader, "get_pack_factory", lambda domain: RecordingPack)
    expected_paths = (str(effective / "current.txt"), str(effective / "current.json"))
    with ExitStack() as stack:
        parent = stack.enter_context(
            Resolver.from_datapacks(datapack_paths=[origin], warm=False)
        )
        if replace_origin:
            original_reopen = Resolver.from_datapacks
            children = []

            def reopen(cls, **kwargs):
                child = original_reopen(**kwargs)
                children.append(child)
                destination = origin / "metadata.json"
                replacement = tmp_path / "replacement.json"
                copyfile(destination, replacement)
                replacement.replace(destination)
                return child

            monkeypatch.setattr(Resolver, "from_datapacks", classmethod(reopen))
            with pytest.raises(ValueError, match="Datapack metadata changed"):
                parent.augment(
                    [{"sku": "CF17", "alias": "Sunbird"}],
                    link_on=["sku"],
                    add_aliases="alias",
                    cache=False,
                )
            assert len(children) == 1
            assert children[0]._closed
            assert not children[0]._loaded_overlays[0].base_path.exists()
            return

        first = stack.enter_context(
            parent.augment(
                [{"sku": "CF17", "stock": "17A"}],
                link_on=["sku"],
                add_codes=["stock"],
            )
        )
        second = stack.enter_context(
            first.augment(
                [{"stock": "17A", "alias": "Sunbird"}],
                link_on=["stock"],
                add_aliases="alias",
            )
        )
        assert factory_calls == [expected_paths] * 3
        base = second._loaded_modules["custom"][0]
        assert base.load_path == origin
        assert base.base_path == effective
        assert base.metadata.distribution == "remote"

        parent.close()
        first.close()
        assert second.resolve_id("Sunbird") == "custom/0"
        assert second.resolve_id("17A", from_system="stock") == "custom/0"


def test_augment_keeps_selected_bases_and_overlays_through_row_intake(
    tmp_path, monkeypatch
):
    from resolvekit.core.byod import build
    from resolvekit.shared.build import base_builder

    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    fixed_time = "2024-01-15T10:00:00+00:00"
    monkeypatch.setattr(base_builder, "_utc_now_iso", lambda: fixed_time)
    original_identity = build.byod_build_identity
    options = []

    def record_options(**kwargs):
        options.append(kwargs["options"])
        return original_identity(**kwargs)

    monkeypatch.setattr(build, "byod_build_identity", record_options)
    with ExitStack() as stack:
        base_paths = []
        for namespace, name, sku in (("z", "Finch", "F1"), ("a", "Fox", "F2")):
            fixture = stack.enter_context(
                Resolver.from_records(
                    [{"name": name, "sku": sku}],
                    name="name",
                    namespace=namespace,
                    codes=["sku"],
                    warm=False,
                )
            )
            base_paths.append(fixture._loaded_modules["custom"][0].base_path)
        base = stack.enter_context(
            Resolver.from_datapacks(datapack_paths=base_paths, warm=False)
        )
        parent = stack.enter_context(
            base.augment(
                [{"sku": "F1", "stock": "F17"}],
                link_on=["sku"],
                add_codes=["stock"],
            )
        )
        base_packs = parent._loaded_modules["custom"]
        prior_overlays = parent._loaded_overlays
        ordered_base = tuple(pack.content for pack in base_packs)
        selected_overlays = tuple(prior_overlays)
        ordered_parents = tuple(pack.content for pack in selected_overlays)
        rows = [{"stock": "F17", "alias": "Sunbird"}]
        augment_options = {"link_on": ["stock"], "add_aliases": "alias"}
        cached = parent.augment(rows, return_report=True, **augment_options)
        stack.enter_context(cached.resolver)
        expected = cached.resolver._loaded_overlays[-1]
        manifest = expected.base_path / "byod_cache.json"
        manifest_before = manifest.read_bytes()

        class RearrangingRows:
            def iter_rows(self, *, named):
                assert named
                base_packs.reverse()
                prior_overlays.clear()
                yield from rows

        for cache in [True, False]:
            report = parent.augment(
                RearrangingRows(),
                return_report=True,
                cache=cache,
                **augment_options,
            )
            stack.enter_context(report.resolver)
            base_packs.reverse()
            prior_overlays[:] = selected_overlays
            assert report.resolver.resolve_id("Sunbird") == "z/0"
            assert (report.linked, report.minted, report.skipped) == (1, 0, 0)
            assert report.ambiguous == cached.ambiguous == 0
            assert report.errors == cached.errors == []
            assert manifest.read_bytes() == manifest_before
            latest = report.resolver._loaded_overlays[-1]
            assert (latest.base_path == expected.base_path) == cache
            assert latest.metadata == expected.metadata
            assert latest.metadata.build_timestamp == fixed_time
            assert latest.metadata.base_module_ids == ["z", "a"]
            assert latest.metadata.byod is not None
            assert latest.metadata.byod.base == ordered_base
            assert latest.metadata.byod.parents == ordered_parents
            assert options[-1]["base_module_ids"] == []


@pytest.mark.parametrize("cache", [True, False])
def test_parent_close_during_intake_preserves_cache_hit_only(
    tmp_path, monkeypatch, cache
):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    with Resolver.from_records(
        [{"name": "Copper Finch", "sku": "CF17"}],
        name="name",
        codes=["sku"],
        warm=False,
    ) as parent:
        rows = [{"sku": "CF17", "alias": "Sunbird"}]
        with parent.augment(rows, link_on=["sku"], add_aliases="alias"):
            pass

        class ClosingRows:
            def iter_rows(self, *, named):
                assert named
                parent.close()
                yield from rows

        if cache:
            with parent.augment(
                ClosingRows(), link_on=["sku"], add_aliases="alias"
            ) as child:
                assert child.resolve_id("Sunbird") == "custom/0"
        else:
            with pytest.raises(RuntimeError, match="closed"):
                parent.augment(
                    ClosingRows(), link_on=["sku"], add_aliases="alias", cache=False
                )


@pytest.mark.parametrize("cache", [True, False])
def test_augment_warmup_failure_releases_child_and_preserves_parent(
    tmp_path, monkeypatch, cache
):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    with Resolver.from_records(
        [{"name": "Copper Finch", "sku": "CF17"}],
        name="name",
        codes=["sku"],
        warm=False,
    ) as parent:
        parent._warm_on_init = True
        warming = []
        closed = []
        original_close = Resolver.close

        def fail_warmup(child):
            warming.append(child)
            raise RuntimeError("simulated warm-up failure")

        def close(child):
            closed.append(child)
            original_close(child)

        monkeypatch.setattr(Resolver, "_start_background_warmup", fail_warmup)
        monkeypatch.setattr(Resolver, "close", close)
        with pytest.raises(RuntimeError, match="simulated warm-up failure"):
            parent.augment(
                [{"sku": "CF17", "alias": "Sunbird"}],
                link_on=["sku"],
                add_aliases="alias",
                cache=cache,
            )
        assert len(warming) == 1
        assert closed == warming
        assert warming[0]._closed
        output_path = warming[0]._loaded_overlays[0].base_path
        assert output_path.exists() == cache
        assert not list(tmp_path.glob("resolvekit-byod-*"))
        assert parent.resolve_id("CF17", from_system="sku") == "custom/0"


@pytest.mark.parametrize("after_reopen", [False, True])
@pytest.mark.parametrize("restored_mtime", [False, True])
def test_augment_rejects_changed_optional_artifact(
    tmp_path, monkeypatch, after_reopen, restored_mtime
):
    import os
    from pathlib import Path
    from shutil import copyfile

    from resolvekit.core.api.loading import pack_loader
    from resolvekit.core.datapack import DataPackMetadata
    from resolvekit.packs.custom.pack import GenericPack

    origin = tmp_path / "pack"
    origin.mkdir()
    with Resolver.from_records(
        [{"name": "Copper Finch", "sku": "CF17"}],
        name="name",
        codes=["sku"],
        cache=False,
        warm=False,
    ) as fixture:
        pack = fixture._loaded_modules["custom"][0]
        copyfile(pack.db_path, origin / pack.db_path.name)
        metadata = pack.metadata.model_dump()

    metadata.update(artifacts={"model": "model.txt", "symspell": "dictionary.txt"})
    DataPackMetadata.model_validate(metadata).to_file(origin / "metadata.json")
    model = origin / "model.txt"
    dictionary = origin / "dictionary.txt"
    model.write_text("first model", encoding="utf-8")
    dictionary.write_text("first dictionary", encoding="utf-8")
    factory_models = []

    if restored_mtime:
        from resolvekit.core import datapack, sqlite_snapshot

        # On Windows, ctime records creation, not the last change.
        generation = datapack.file_generation
        monkeypatch.setattr(sqlite_snapshot, "_RELIABLE_CTIME", False)
        monkeypatch.setattr(
            datapack, "file_generation", lambda st: (*generation(st)[:-1], 0)
        )

    def rewrite(path):
        previous = path.stat()
        path.write_bytes(path.read_bytes().replace(b"first", b"other"))
        os.utime(path, ns=(previous.st_atime_ns, previous.st_mtime_ns))

    class ReadingPack(GenericPack):
        def __init__(self, *, model_path):
            factory_models.append(Path(model_path).read_text(encoding="utf-8"))
            super().__init__()

    monkeypatch.setattr(pack_loader, "get_pack_factory", lambda domain: ReadingPack)

    class Rows:
        def iter_rows(self, *, named):
            assert named
            if restored_mtime and not after_reopen:
                rewrite(model)
            elif not after_reopen:
                replacement = tmp_path / "replacement.txt"
                replacement.write_text("second model", encoding="utf-8")
                replacement.replace(model)
            yield {"sku": "CF17", "alias": "Sunbird"}

    with Resolver.from_datapacks(datapack_paths=[origin], warm=False) as parent:
        original_reopen = Resolver.from_datapacks
        children = []

        def reopen(cls, **kwargs):
            child = original_reopen(**kwargs)
            children.append(child)
            if after_reopen and restored_mtime:
                rewrite(dictionary)
            elif after_reopen:
                dictionary.unlink()
            return child

        monkeypatch.setattr(Resolver, "from_datapacks", classmethod(reopen))
        with pytest.raises(ValueError, match="Datapack artifact changed"):
            parent.augment(Rows(), link_on=["sku"], add_aliases="alias", cache=False)
        if after_reopen:
            assert factory_models == ["first model", "first model"]
            assert len(children) == 1
            assert children[0]._closed
            assert not children[0]._loaded_overlays[0].base_path.exists()
        else:
            assert factory_models == ["first model"]
            assert children == []
