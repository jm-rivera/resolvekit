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
