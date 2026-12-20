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
