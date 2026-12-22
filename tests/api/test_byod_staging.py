"""BYOD cache equivalence, effective overlay vocabulary, and staged recipes."""

from datetime import date
from pathlib import Path

import pytest

from resolvekit import Resolver, ResolverSpec
from resolvekit.capabilities import (
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    SourceCapability,
)
from resolvekit.core import overlay_loader
from resolvekit.core.byod import build
from resolvekit.core.byod.builder import GenericDataPackBuilder
from resolvekit.core.errors import UnknownOutputError
from resolvekit.extensions import CandidateSource
from resolvekit.specs import Overlay, RecordSource


@pytest.mark.parametrize("reverse", [False, True])
def test_byod_key_uses_built_label(tmp_path, monkeypatch, reverse):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    rows = [
        [{"label": ["Alpha", "Beta"]}],
        [{"label": ("Alpha", "Beta")}],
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
            entity = hit.store_for_domain("custom").get_entity("custom/0")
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
@pytest.mark.parametrize("lookup_override", ["resolver", "runner"])
def test_augment_cache_bypasses_opaque_lookups(
    tmp_path, monkeypatch, reverse, lookup_override
):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))

    class RemappedStore:
        def __init__(self, base):
            self.base = base

        def __getattr__(self, name):
            return getattr(self.base, name)

        def lookup_code(self, system, value):
            return self.base.lookup_code(system, {"east": "west"}.get(value, value))

    class RemappedResolver(Resolver):
        def store_for_domain(self, domain):
            return RemappedStore(super().store_for_domain(domain))

    class RemappedRunnerResolver(Resolver):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            original = self._runner.store_for_domain
            self._runner.store_for_domain = lambda domain: RemappedStore(
                original(domain)
            )

    subclass = (
        RemappedResolver if lookup_override == "resolver" else RemappedRunnerResolver
    )
    pairs = [(Resolver, "custom/0"), (subclass, "custom/1")]
    if reverse:
        pairs.reverse()
    with Resolver.from_records(
        [{"name": "East", "reg": "east"}, {"name": "West", "reg": "west"}],
        name="name",
        codes=["reg"],
        cache=False,
        warm=False,
    ) as base:
        path = base._selection.bases[0].load_path
        for cls, expected in pairs:
            with (
                cls.from_datapacks(datapack_paths=[path], warm=False) as parent,
                parent.augment(
                    [{"reg": "east", "alias": "Affiliate"}],
                    link_on=["reg"],
                    add_aliases="alias",
                ) as child,
            ):
                assert child.resolve_id("Affiliate") == expected
                directory = child._selection.overlays[-1].load_path
                assert directory.is_relative_to(tmp_path) is (cls is Resolver)
            if cls is subclass:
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
            pytest.warns(DeprecationWarning, match="ID column 'key' is null"),
            Resolver.from_records(
                rows, name="name", id="key", attrs="rest", cache=cache, warm=False
            ) as resolver,
        ):
            entity = resolver.store_for_domain("custom").get_entity("custom/0")
            assert entity is not None
            assert entity.attributes == {"date": "2026-06-10"}
            identities.append(resolver._selection.bases[0].content)
    assert identities.count(identities[0]) == 3


class _Registrations(CandidateSource):
    @property
    def name(self):
        return "registrations"

    def supports(self, domain_pack_id):
        return domain_pack_id == "custom"

    def generate(self, ctx):
        return []


def _source(factory=_Registrations):
    return SourceCapability(
        id="registrations",
        version="1",
        domain="custom",
        provides="exact_code",
        requires_code_system="reg",
        factory=factory,
    )


@pytest.mark.parametrize("visible", [False, True])
def test_restricted_overlay_vocabulary_matches_visibility(tmp_path, visible):
    with GenericDataPackBuilder(tmp_path / "overlay") as writer:
        writer.create_database()
        writer.add_entity("custom/hidden", "custom", "Hidden", "hidden")
        writer.add_code("custom/hidden", "reg", "R17", "r17")
        if visible:
            writer.add_entity("custom/0", "custom", "Visible", "visible")
            writer.add_code("custom/0", "reg", "R18", "r18")
        writer.finalize()
        writer.build_overlay_metadata(
            datapack_id="restricted",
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
                "reg" in resolver.store_for_domain("custom").code_systems()
            ) is visible
            if not visible:
                with pytest.raises(ValueError, match="link_on contains unknown system"):
                    resolver.augment([{"reg": "R17"}], link_on=["reg"], cache=False)
        if visible:
            with Resolver.from_datapacks(
                datapack_paths=paths,
                capabilities=[ExactMatching(), _source()],
                default_to="reg",
                warm=False,
            ) as resolver:
                assert resolver.resolve("Visible") == "R18"
        else:
            with pytest.raises(UnknownOutputError):
                Resolver.from_datapacks(
                    datapack_paths=paths, default_to="reg", warm=False
                )
            with pytest.raises(ValueError, match="requires code system 'reg'"):
                Resolver.from_datapacks(
                    datapack_paths=paths,
                    capabilities=[ExactMatching(), _source()],
                    warm=False,
                )


def test_subclass_recipe_binds_final_options_once():
    calls = []

    def factory():
        calls.append("source")
        return _Registrations()

    class LocalResolver(Resolver):
        @classmethod
        def from_records(cls, data, **options):
            calls.append("records")
            return super().from_records(data, **options)

        def _start_background_warmup(self, *args, **kwargs):
            calls.append("warm")
            return super()._start_background_warmup(*args, **kwargs)

    spec = ResolverSpec(
        records=RecordSource("base", name="name", cache=False),
        overlays=[Overlay("layer", link_on=["name"], add_codes=["reg"], cache=False)],
        default_to="reg",
        capabilities=[ExactMatching(), _source(factory)],
    )
    with LocalResolver.from_spec(
        spec,
        inputs={
            "base": [{"name": "Lunar"}],
            "layer": [{"name": "Lunar", "reg": "L17"}],
        },
    ) as resolver:
        assert resolver.resolve("Lunar") == "L17"
        assert calls == ["records", "source", "warm"]
    assert all(not Path(pack.load_path).exists() for pack in resolver._selection.packs)


class _ThresholdResolver(Resolver):
    @classmethod
    def from_records(cls, data, **options):
        options.setdefault("confidence_threshold", 0.42)
        return super().from_records(data, **options)


class _ExactResolver(Resolver):
    @classmethod
    def from_records(cls, data, **options):
        options["max_query_length"] = 7
        options.setdefault("capabilities", [ExactMatching()])
        return super().from_records(data, **options)


class _TenantResolver(Resolver):
    def augment(self, *args, **kwargs):
        resolver = super().augment(*args, **kwargs)
        resolver.tenant = "x"
        return resolver


class _DecliningResolver(Resolver):
    def augment(self, data, **kwargs):
        rows = [row for row in data if row.get("reg")]
        return super().augment(rows, **kwargs) if rows else self


def _open_layered(cls, *, layers=None, **settings):
    layers = layers or [[{"name": "Lunar", "reg": "L17"}]]
    names = [f"layer{i}" for i in range(len(layers))]
    spec = ResolverSpec(
        records=RecordSource("base", name="name", cache=False),
        overlays=[
            Overlay(name, link_on=["name"], add_codes=["reg"], cache=False)
            for name in names
        ],
        **{"warm": False, **settings},
    )
    inputs = {"base": [{"name": "Lunar"}], **dict(zip(names, layers, strict=True))}
    return cls.from_spec(spec, inputs=inputs)


@pytest.mark.parametrize("default_to", [None, "reg"])
@pytest.mark.parametrize(
    ("cls", "threshold", "length", "capabilities", "tenant"),
    [
        (
            _ThresholdResolver,
            0.42,
            1000,
            (DefaultMatching(), ConfidenceThreshold(0.42)),
            None,
        ),
        (_ExactResolver, None, 7, (ExactMatching(),), None),
        (_TenantResolver, None, 1000, (DefaultMatching(),), "x"),
    ],
)
def test_subclass_settings_survive_overlays(
    cls, threshold, length, capabilities, tenant, default_to
):
    with _open_layered(cls, default_to=default_to) as resolver:
        assert resolver._open_options().confidence_threshold == threshold
        assert resolver._max_query_length == length
        assert resolver.capabilities == capabilities
        assert getattr(resolver, "tenant", None) == tenant
        if default_to is not None:
            assert resolver.resolve("Lunar") == "L17"


def test_spec_capabilities_override_a_subclass_default():
    with _open_layered(
        _ThresholdResolver, capabilities=[ExactMatching()], default_to="reg"
    ) as resolver:
        assert resolver.capabilities == (ExactMatching(),)
        assert resolver.resolve("Lunar") == "L17"


def test_final_options_apply_when_a_subclass_declines_the_last_layer():
    layers = [[{"name": "Lunar", "reg": "L17"}], [{"name": "Lunar", "reg": None}]]
    with _open_layered(
        _DecliningResolver, layers=layers, default_to="reg", trace=True
    ) as resolver:
        assert resolver.resolve("Lunar") == "L17"
        assert resolver._open_options().trace is True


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
        records=RecordSource("base", name="name", cache=False),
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


@pytest.mark.parametrize("custom_loader", [False, True])
def test_recipe_closes_private_layers_after_final_open_failure(
    monkeypatch, custom_loader
):
    paths = []
    prepare_build_dir = build.prepare_build_dir

    def track_directory(*args, **kwargs):
        directory, final = prepare_build_dir(*args, **kwargs)
        paths.append(directory)
        return directory, final

    class LocalResolver(Resolver):
        @classmethod
        def from_records(cls, data, **options):
            return super().from_records(data, **options)

    monkeypatch.setattr(build, "prepare_build_dir", track_directory)
    cls = LocalResolver if custom_loader else Resolver
    spec = ResolverSpec(
        records=RecordSource("base", name="name", cache=False),
        overlays=[Overlay("layer", link_on=["name"], add_codes=["reg"], cache=False)],
        default_to="unavailable",
        warm=False,
    )
    with pytest.raises(UnknownOutputError):
        cls.from_spec(
            spec,
            inputs={
                "base": [{"name": "Lunar"}],
                "layer": [{"name": "Lunar", "reg": "L17"}],
            },
        )
    assert len(paths) == 2
    assert all(not directory.exists() for directory in paths)
