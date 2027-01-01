"""BYOD cache equivalence, effective overlay vocabulary, and staged recipes."""

import math
import time
from datetime import date
from pathlib import Path

import pytest

from resolvekit import Resolver, ResolverSpec
from resolvekit._core import overlay_loader
from resolvekit._core.errors import UnknownOutputError
from resolvekit._shared.build import BaseDataPackBuilder
from resolvekit.capabilities import (
    ExactMatching,
    FuzzyMatching,
)
from resolvekit.errors import ResolvekitWarning
from resolvekit.specs import Datapacks, Modules, Overlay, RecordSource


@pytest.mark.parametrize("reverse", [False, True])
def test_byod_key_uses_built_label(tmp_path, monkeypatch, reverse):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    rows = [
        [{"label": 1}],
        [{"label": True}],
    ]
    if reverse:
        rows.reverse()
    for value in rows:
        with (
            Resolver.from_records(value, name="label", attrs="rest", warm=False) as hit,
            Resolver.from_records(
                value, name="label", attrs="rest", cache=False, warm=False
            ) as fresh,
        ):
            assert hit.fingerprint() == fresh.fingerprint()
            entity = hit._runner.store_for_domain("custom").get_entity("custom/0")
            assert entity is not None
            assert entity.canonical_name == str(value[0]["label"])


@pytest.mark.parametrize("value", [{"a": 1, "b": 2}, {"b": 2, "a": 1}, [1, 2]])
def test_byod_errors_before_caching_unreadable_nested_attributes(
    tmp_path, monkeypatch, value
):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    for cache in [True, False]:
        with pytest.raises(ValueError, match="record 0: attribute column 'attr'"):
            Resolver.from_records(
                [{"name": "Lunar", "attr": value}],
                name="name",
                attrs="rest",
                cache=cache,
            )
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("reverse", [False, True])
def test_augment_cache_bypasses_opaque_lookups(tmp_path, monkeypatch, reverse):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))

    class RemappedStore:
        def __init__(self, base):
            self.base = base

        def __getattr__(self, name):
            return getattr(self.base, name)

        def lookup_code(self, system, value):
            return self.base.lookup_code(system, {"east": "west"}.get(value, value))

    class LocalResolver(Resolver):
        pass

    # The same bytes link another way once the runner gives another store, and a
    # subclass can open them its own way.
    parents = [(Resolver, False), (Resolver, True), (LocalResolver, False)]
    if reverse:
        parents.reverse()
    with Resolver.from_records(
        [{"name": "East", "reg": "east"}, {"name": "West", "reg": "west"}],
        name="name",
        codes=["reg"],
        cache=False,
        warm=False,
    ) as base:
        path = base._selection.bases[0].load_path
        for cls, remapped in parents:
            with cls.from_datapacks(datapack_paths=[path], warm=False) as parent:
                if remapped:
                    store = RemappedStore(parent._runner.store_for_domain("custom"))
                    monkeypatch.setattr(
                        parent._runner, "store_for_domain", lambda _, store=store: store
                    )
                with parent.augment(
                    [{"reg": "east", "alias": "Affiliate"}],
                    link_on=["reg"],
                    add_aliases="alias",
                ) as child:
                    expected = "custom/1" if remapped else "custom/0"
                    assert child.resolve_id("Affiliate") == expected
                    directory = child._selection.overlays[-1].load_path
                    shared = cls is Resolver and not remapped
                    assert directory.is_relative_to(tmp_path) is shared
            if not shared:
                assert not directory.exists()


def test_augment_validates_attrs_even_if_the_row_has_no_match(tmp_path, monkeypatch):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    with Resolver.from_records(
        [{"name": "Lunar", "reg": "L17"}],
        name="name",
        codes=["reg"],
        cache=False,
        warm=False,
    ) as base:
        with pytest.raises(ValueError, match="record 0: attribute column 'attr'"):
            base.augment(
                [{"reg": "missing", "attr": [1, 2]}],
                link_on=["reg"],
                add_attrs=["attr"],
                on_miss="skip",
            )
        assert base.resolve_id("Lunar") == "custom/0"
    assert not list(tmp_path.iterdir())


def test_nullable_first_link_falls_through_to_second_key():
    pd = pytest.importorskip("pandas")
    overlay = pd.DataFrame(
        {
            "reg": pd.Series([pd.NaT], dtype="object"),
            "sku": ["42"],
            "alias": ["Bluebird"],
        }
    )
    with Resolver.from_records(
        [{"name": "Lunar", "reg": "L17", "sku": "42"}],
        name="name",
        codes=["reg", "sku"],
        cache=False,
        warm=False,
    ) as base:
        report = base.augment(
            overlay,
            link_on=["reg", "sku"],
            add_aliases="alias",
            cache=False,
            return_report=True,
        )
        with report.resolver as child:
            assert report.linked == 1
            assert child.resolve_id("Bluebird") == "custom/0"


def test_nullable_id_and_scalar_date_agree_between_cached_and_private_builds(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    pd = pytest.importorskip("pandas")
    rows = pd.DataFrame(
        {
            "name": ["Visible"],
            "key": pd.Series([pd.NaT], dtype="object"),
            "date": [date(2026, 6, 10)],
        }
    )
    identities = []
    for cache in [True, True, False]:
        with (
            pytest.warns(ResolvekitWarning, match="ID column 'key' is null"),
            Resolver.from_records(
                rows, name="name", id="key", attrs="rest", cache=cache, warm=False
            ) as resolver,
        ):
            entity = resolver._runner.store_for_domain("custom").get_entity("custom/0")
            assert entity is not None
            assert entity.attributes == {"date": "2026-06-10"}
            identities.append(resolver._selection.bases[0].content)
    assert identities.count(identities[0]) == 3


@pytest.mark.parametrize("visible", [False, True])
def test_restricted_overlay_vocabulary_matches_visibility(tmp_path, visible):
    with BaseDataPackBuilder(tmp_path / "overlay") as writer:
        writer.create_database()
        writer.add_entity(
            "custom/hidden",
            "custom",
            "Hidden",
            "hidden",
            attrs={"fleet": 7, "load": math.nan},
        )
        writer.add_code("custom/hidden", "reg", "R17", "r17")
        if visible:
            writer.add_entity(
                "custom/0",
                "custom",
                "Visible",
                "visible",
                attrs={"fleet": 8, "load": math.nan},
            )
            writer.add_code("custom/0", "reg", "R18", "r18")
        writer.finalize()
        writer.build_overlay_metadata(
            datapack_id="restricted",
            domain_pack_id="custom",
            feature_schema_version="custom.features.v1",
            source_datasets=["fixture"],
            link_keys=["name"],
            base_module_ids=["custom"],
            allow_new_entities=False,
        )
    with Resolver.from_records(
        [{"name": "Visible"}],
        name="name",
        cache=False,
        warm=False,
    ) as base:
        paths = [base._selection.bases[0].load_path, tmp_path / "overlay"]
        with Resolver.from_datapacks(datapack_paths=paths, warm=False) as resolver:
            assert (
                "reg" in resolver.profile.for_domain("custom").code_systems
            ) is visible
            assert (
                "reg" in resolver._runner.store_for_domain("custom").code_systems()
            ) is visible
            if not visible:
                with pytest.raises(ValueError, match="link_on contains unknown system"):
                    resolver.augment([{"reg": "R17"}], link_on=["reg"], cache=False)
        if visible:
            with Resolver.from_datapacks(
                datapack_paths=paths,
                capabilities=[ExactMatching()],
                warm=False,
            ) as resolver:
                assert resolver.to("reg").resolve("Visible") == "R18"
                assert resolver.to("fleet").resolve("Visible") == "8"
        else:
            with Resolver.from_datapacks(datapack_paths=paths, warm=False) as resolver:
                for name in ("reg", "fleet"):
                    with pytest.raises(UnknownOutputError):
                        resolver.to(name)


@pytest.mark.parametrize(
    ("source", "method"),
    [
        (RecordSource("base", name="name"), "augment"),
        (Modules(), "augment"),
        (Datapacks(["unused"]), "from_datapacks"),
    ],
)
def test_recipe_with_overlays_rejects_an_overridden_method(source, method):
    cls = type("LocalResolver", (Resolver,), {method: lambda *args, **kwargs: None})
    spec = ResolverSpec(
        sources=[source],
        overlays=[Overlay("layer", link_on=["name"], add_aliases="alias")],
    )
    # Binding names are not checked first: no layer can be applied to this class.
    with pytest.raises(ValueError, match=rf"\b{method}\(\)"):
        cls.from_spec(spec)


def test_recipe_overlays_keep_a_subclass_and_its_settings():
    calls = []

    class LocalResolver(Resolver):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.tenant = "x"

        def _start_background_warmup(self, *args, **kwargs):
            calls.append("warm")
            return super()._start_background_warmup(*args, **kwargs)

    spec = ResolverSpec(
        sources=[RecordSource("base", name="name", cache=False)],
        overlays=[Overlay("layer", link_on=["name"], add_codes=["reg"], cache=False)],
        capabilities=[ExactMatching()],
    )
    with LocalResolver.from_spec(
        spec,
        inputs={
            "base": [{"name": "Lunar"}],
            "layer": [{"name": "Lunar", "reg": "L17"}],
        },
    ) as resolver:
        assert isinstance(resolver, LocalResolver)
        assert resolver.tenant == "x"
        assert resolver.resolve("Lunar", to="reg") == "L17"
        assert calls == ["warm"]
    paths = [Path(pack.load_path) for pack in resolver._selection.packs]
    # The warm-up holds the files until it ends.
    for _ in range(100):
        if not any(path.exists() for path in paths):
            break
        time.sleep(0.1)
    assert not any(path.exists() for path in paths)


@pytest.mark.parametrize("selected", [None, (FuzzyMatching(),)])
def test_recipe_without_overlays_uses_the_datapack_loader_of_a_subclass(selected):
    class LocalResolver(Resolver):
        @classmethod
        def from_datapacks(cls, **options):
            options.setdefault("capabilities", [ExactMatching()])
            return super().from_datapacks(**options)

        def augment(self, *args, **kwargs):
            return super().augment(*args, **kwargs)

    recipe = {"sources": [RecordSource("base", name="name", cache=False)]}
    if selected is not None:
        recipe["capabilities"] = selected
    with LocalResolver.from_spec(
        recipe, inputs={"base": [{"name": "Lunar"}]}
    ) as resolver:
        assert isinstance(resolver, LocalResolver)
        assert resolver.capabilities == (selected or (ExactMatching(),))


@pytest.mark.parametrize("cache", [False, True])
def test_recipe_validates_each_new_overlay_once(tmp_path, monkeypatch, cache):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    original = overlay_loader._verified_entity_ids
    calls = []

    def observe(pack, created):
        calls.append(pack.module_id)
        return original(pack, created)

    monkeypatch.setattr(overlay_loader, "_verified_entity_ids", observe)
    overlays = [
        Overlay(f"layer{i}", link_on=["name"], add_aliases="alias", cache=cache)
        for i in range(4)
    ]
    spec = ResolverSpec(
        sources=[RecordSource("base", name="name", cache=False)],
        overlays=overlays,
        capabilities=[ExactMatching()],
        warm=False,
    )
    inputs = {
        layer.input: [{"name": "Lunar", "alias": layer.input}] for layer in overlays
    }
    for _ in range(2 if cache else 1):
        with Resolver.from_spec(
            spec, inputs=inputs | {"base": [{"name": "Lunar"}]}
        ) as resolver:
            assert resolver.resolve_id("layer3") == "custom/0"
        assert len(calls) == len(overlays)
        calls.clear()
