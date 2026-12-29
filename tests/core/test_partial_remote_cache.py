"""An explicit module selection loads exactly the named set.

``from_modules(module_ids=[...])`` does not depend on cache or on-disk state.
Declared ``module_dependencies`` are advisory and never auto-loaded, so naming
one module does not queue or download its siblings, even cached ones. Otherwise
a dev box with a cached remote sibling would resolve differently from a
deployment that holds only the named modules. ``auto()`` loads the modules whose
data ships with their package, whatever is cached.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from resolvekit import Resolver
from resolvekit.core.api.loading import module_catalog
from resolvekit.core.datapack import DataPackMetadata, LoadedDataPack
from resolvekit.core.errors import DataPackNotAvailableError


def _metadata(
    module_id: str,
    *,
    distribution: str = "bundled",
    module_dependencies: list[str] | None = None,
) -> DataPackMetadata:
    kwargs: dict = {
        "datapack_id": f"{module_id}-v2026.1",
        "module_id": module_id,
        "domain_pack_id": module_id.split(".", maxsplit=1)[0],
        "entity_schema_version": "1.0",
        "feature_schema_version": f"{module_id.split('.', maxsplit=1)[0]}.features.v1",
        "build_timestamp": "2026-01-01T00:00:00Z",
        "distribution": distribution,
        "module_dependencies": module_dependencies or [],
    }
    if distribution == "remote":
        from resolvekit.core.datapack import RemoteArtifactSpec

        kwargs["remote_artifacts"] = {
            "sqlite": RemoteArtifactSpec(
                url=f"https://example.com/{module_id}.sqlite.gz",
                sha256="0" * 64,
                gz_sha256="0" * 64,
                size_mb=1.0,
            ),
        }
    return DataPackMetadata(**kwargs)


def test_from_datapacks_preflight_skips_uncached_excluded_domain(
    tmp_path, monkeypatch, geo_test_datapack
):
    monkeypatch.setenv("RESOLVEKIT_OFFLINE", "1")
    monkeypatch.setattr("resolvekit.core.remote.is_cached", lambda metadata: False)
    remote = tmp_path / "uncached"
    remote.mkdir()
    _metadata("org.remote", distribution="remote").to_file(remote / "metadata.json")

    with Resolver.from_datapacks(
        datapack_paths=[remote, geo_test_datapack], domains=["geo"], warm=False
    ) as resolver:
        assert resolver.domains == ["geo"]

    with pytest.raises(DataPackNotAvailableError, match=r"org\.remote"):
        Resolver.from_datapacks(datapack_paths=[remote, geo_test_datapack], warm=False)


@pytest.fixture()
def fake_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A synthetic module registry with controllable metadata and cache state.

    Returns a helper to register modules; patches list_available_modules,
    load_module_metadata, and is_cached accordingly.
    """
    paths: dict[str, Path] = {}
    metadatas: dict[str, DataPackMetadata] = {}
    cached: set[str] = set()

    def register(
        module_id: str,
        *,
        distribution: str = "bundled",
        module_dependencies: list[str] | None = None,
        is_cached: bool = False,
        data_present: bool = True,
        base_module_ids: list[str] | None = None,
    ) -> DataPackMetadata:
        path = tmp_path / module_id.replace(".", "_")
        path.mkdir(exist_ok=True)
        (path / "metadata.json").touch()
        meta = _metadata(
            module_id,
            distribution=distribution,
            module_dependencies=module_dependencies,
        )
        if base_module_ids:
            meta = meta.model_copy(
                update={"pack_type": "overlay", "base_module_ids": base_module_ids}
            )
        if distribution == "bundled" and data_present:
            (path / meta.store_file).touch()
        if is_cached:
            cached.add(module_id)
        paths[module_id] = path
        metadatas[module_id] = meta
        return meta

    def fake_list_available_modules() -> dict[str, Path]:
        return dict(paths)

    def fake_load_module_metadata(
        module_id: str, path: Path, *, overrides=None
    ) -> DataPackMetadata:
        return metadatas[module_id]

    def fake_is_cached(metadata: DataPackMetadata) -> bool:
        return metadata.module_id in cached

    monkeypatch.setattr(
        module_catalog, "list_available_modules", fake_list_available_modules
    )
    monkeypatch.setattr(
        "resolvekit.core.module_registry.list_available_modules",
        fake_list_available_modules,
    )
    monkeypatch.setattr(
        "resolvekit.core.module_registry.load_module_metadata",
        fake_load_module_metadata,
    )
    monkeypatch.setattr(
        "resolvekit.core.module_registry.get_manifest_overrides", lambda: {}
    )
    monkeypatch.setattr("resolvekit.core.remote.is_cached", fake_is_cached)
    return register


def _loaded_pack(meta: DataPackMetadata, path: Path) -> LoadedDataPack:
    return LoadedDataPack(meta, path)


class TestValidateModuleDependencies:
    def test_remote_uncached_dependency_is_soft(self, fake_registry, tmp_path):
        meta = fake_registry(
            "geo.admin1",
            distribution="remote",
            module_dependencies=["geo.admin2", "geo.countries"],
            is_cached=True,
        )
        fake_registry("geo.admin2", distribution="remote", is_cached=False)
        countries = fake_registry("geo.countries")

        base_packs = {
            "geo.admin1": _loaded_pack(meta, tmp_path / "geo_admin1"),
            "geo.countries": _loaded_pack(countries, tmp_path / "geo_countries"),
        }
        # geo.admin2 is declared but remote-and-uncached: no error.
        module_catalog._validate_module_dependencies(base_packs, {}, set())

    def test_remote_cached_dependency_is_soft(self, fake_registry, tmp_path):
        meta = fake_registry(
            "geo.admin1",
            distribution="remote",
            module_dependencies=["geo.admin2"],
            is_cached=True,
        )
        fake_registry("geo.admin2", distribution="remote", is_cached=True)

        base_packs = {"geo.admin1": _loaded_pack(meta, tmp_path / "geo_admin1")}
        # geo.admin2 is remote and never auto-loaded, so its absence is soft
        # whether or not it is cached.
        module_catalog._validate_module_dependencies(base_packs, {}, set())

    def test_bundled_dependency_not_loaded_is_soft(self, fake_registry, tmp_path):
        meta = fake_registry(
            "org.governments",
            module_dependencies=["org.institutions"],
        )
        fake_registry("org.institutions")

        base_packs = {
            "org.governments": _loaded_pack(meta, tmp_path / "org_governments")
        }
        # module_dependencies are advisory, so a selection without the declared
        # org.institutions is accepted although the registry has that module.
        module_catalog._validate_module_dependencies(base_packs, {}, set())

    def test_uninstalled_dependency_is_soft(self, fake_registry, tmp_path):
        meta = fake_registry(
            "geo.admin1",
            distribution="remote",
            module_dependencies=["geo.nonexistent"],
            is_cached=True,
        )
        base_packs = {"geo.admin1": _loaded_pack(meta, tmp_path / "geo_admin1")}
        # The registry cannot tell an uninstalled dependency from a typo, and
        # partial installs are supported, so neither blocks loading. The release
        # pipeline checks pack integrity.
        module_catalog._validate_module_dependencies(base_packs, {}, set())


class TestResolveRequestedModulePaths:
    def test_explicit_request_is_exactly_the_named_set(self, fake_registry):
        # Declared dependencies are never expanded, whether remote or bundled.
        fake_registry(
            "geo.admin1",
            distribution="remote",
            module_dependencies=["geo.admin2", "geo.cities", "geo.countries"],
            is_cached=True,
        )
        fake_registry("geo.admin2", distribution="remote", is_cached=False)
        fake_registry("geo.cities", distribution="remote", is_cached=False)
        fake_registry("geo.countries")

        resolved = module_catalog._resolve_requested_module_paths(["geo.admin1"])
        assert set(resolved) == {"geo.admin1"}

    def test_explicit_request_excludes_cached_remote_deps(self, fake_registry):
        # geo.admin1 is a cached remote pack and still stays out of the selection.
        fake_registry(
            "geo.admin2",
            distribution="remote",
            module_dependencies=["geo.admin1"],
            is_cached=True,
        )
        fake_registry("geo.admin1", distribution="remote", is_cached=True)

        resolved = module_catalog._resolve_requested_module_paths(["geo.admin2"])
        assert set(resolved) == {"geo.admin2"}

    def test_explicit_request_of_multiple_loads_exactly_those(self, fake_registry):
        # Naming several modules loads exactly that set. The caller opts in to
        # each one explicitly (e.g. cities + countries for city resolution
        # backed by country context).
        fake_registry(
            "geo.cities",
            distribution="remote",
            module_dependencies=["geo.admin1", "geo.countries"],
            is_cached=True,
        )
        fake_registry("geo.admin1", distribution="remote", is_cached=True)
        fake_registry("geo.countries")

        resolved = module_catalog._resolve_requested_module_paths(
            ["geo.cities", "geo.countries"]
        )
        reversed_request = module_catalog._resolve_requested_module_paths(
            ["geo.countries", "geo.cities"]
        )
        assert (
            list(resolved) == list(reversed_request) == ["geo.cities", "geo.countries"]
        )

    def test_manifest_then_stable_extension_order(self, fake_registry, monkeypatch):
        for key in ["geo.z", "geo.b", "geo.a", "geo.c"]:
            fake_registry(key)
        monkeypatch.setattr(
            "resolvekit.core.module_registry.get_canonical_manifest_paths",
            lambda: {"geo.c": Path("c"), "geo.b": Path("b")},
        )
        resolved = module_catalog._resolve_requested_module_paths(
            ["geo.b", "geo.z", "geo.c", "geo.a"]
        )
        assert list(resolved) == ["geo.c", "geo.b", "geo.a", "geo.z"]

    def test_auto_mode_skips_remote_modules(self, fake_registry):
        fake_registry(
            "geo.admin1",
            distribution="remote",
            module_dependencies=["geo.admin2", "geo.countries"],
            is_cached=True,
        )
        fake_registry("geo.admin2", distribution="remote", is_cached=False)
        fake_registry("geo.countries", module_dependencies=["geo.admin1"])
        fake_registry("acme.places")

        resolved = module_catalog._resolve_requested_module_paths(None)
        assert set(resolved) == {"acme.places", "geo.countries"}

    def test_auto_mode_skips_an_overlay_on_remote_data(self, fake_registry):
        fake_registry("geo.countries")
        fake_registry("geo.cities", distribution="remote", is_cached=True)
        fake_registry("acme.aliases", base_module_ids=["geo.countries"])
        fake_registry("acme.districts", base_module_ids=["geo.cities"])

        resolved = module_catalog._resolve_requested_module_paths(None)
        assert set(resolved) == {"acme.aliases", "geo.countries"}
        named = module_catalog._resolve_requested_module_paths(["acme.districts"])
        assert set(named) == {"acme.districts", "geo.cities"}


@pytest.mark.requires_remote_data
def test_named_resolver_with_only_admin1_downloaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Download one remote tier into a fresh cache, then load it by name."""
    import resolvekit
    from resolvekit.core.config import _reset_config

    _reset_config()
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("RESOLVEKIT_AUTO_DOWNLOAD", "1")
    try:
        resolvekit.download("geo.admin1")
        with Resolver.from_modules(
            module_ids=["geo.countries", "geo.admin1"], warm=False
        ) as resolver:
            assert resolver.resolve_id("Bavaria") is not None
    finally:
        _reset_config()
