"""An explicit module selection is authoritative and independent of cache or
on-disk state: ``from_modules(module_ids=[...])`` loads exactly the named set.
Declared ``module_dependencies`` are advisory cross-references — never
auto-loaded — so naming one module never transitively queues (or downloads) its
siblings, even ones already sitting in the local cache. ``auto()`` separately
loads whatever is locally available.

This guards two failures:

* The 0.1.0 failure where ``download("geo.admin1")`` followed by
  ``Resolver.auto()`` raised ``MissingModuleDependencyError`` demanding
  geo.admin2/geo.admin3/geo.cities.
* The "locally right, deployed wrong" failure where a remote sibling cached on
  a dev box (e.g. geo.admin2) silently joined an explicit selection that didn't
  name it, changing resolution versus a lean deployment that bakes only the
  named modules.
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
    ) -> DataPackMetadata:
        path = tmp_path / module_id.replace(".", "_")
        path.mkdir(exist_ok=True)
        (path / "metadata.json").touch()
        meta = _metadata(
            module_id,
            distribution=distribution,
            module_dependencies=module_dependencies,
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
        # geo.admin2 is remote: it is never silently auto-loaded, so its
        # absence is soft regardless of cache state. Whether or not admin2
        # happens to be cached must not change the load set — otherwise
        # resolution diverges between a dev box and a lean deployment.
        module_catalog._validate_module_dependencies(base_packs, {}, set())

    def test_bundled_dependency_not_loaded_is_soft(self, fake_registry, tmp_path):
        meta = fake_registry(
            "org.governments",
            module_dependencies=["org.providers"],
        )
        fake_registry("org.providers")

        base_packs = {
            "org.governments": _loaded_pack(meta, tmp_path / "org_governments")
        }
        # module_dependencies are advisory: an authoritative selection that names
        # org.governments but not its declared org.providers is honored, not
        # rejected. (org.providers exists in the registry — it simply wasn't
        # requested.)
        module_catalog._validate_module_dependencies(base_packs, {}, set())

    def test_uninstalled_dependency_is_soft(self, fake_registry, tmp_path):
        meta = fake_registry(
            "geo.admin1",
            distribution="remote",
            module_dependencies=["geo.nonexistent"],
            is_cached=True,
        )
        base_packs = {"geo.admin1": _loaded_pack(meta, tmp_path / "geo_admin1")}
        # A declared dependency that isn't installed at all is advisory like any
        # other: an uninstalled real dependency and a typo are indistinguishable
        # from the registry's view, and partial installs are first-class, so
        # neither blocks loading the named module. (Build-time pack integrity is
        # checked in the release pipeline, not at every resolver construction.)
        module_catalog._validate_module_dependencies(base_packs, {}, set())


class TestResolveRequestedModulePaths:
    def test_explicit_request_is_exactly_the_named_set(self, fake_registry):
        # Authoritative selection: naming geo.admin1 loads exactly geo.admin1.
        # Declared module_dependencies are advisory and never auto-expanded —
        # not the remote siblings (admin2, cities) and not even the bundled
        # geo.countries. The load set is a pure function of the argument.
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
        # The "locally right, deployed wrong" bug: a remote sibling sitting in
        # the dev box's cache must NOT join an explicit selection that didn't
        # name it. Naming geo.admin2 loads exactly geo.admin2, even though its
        # declared dependency geo.admin1 is a cached remote pack — so a lean
        # deployment (admin1 absent) resolves identically.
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
        # Naming several modules loads exactly that set — the caller opts in to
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

    def test_auto_mode_skips_uncached_remote_modules(self, fake_registry):
        fake_registry(
            "geo.admin1",
            distribution="remote",
            module_dependencies=["geo.admin2", "geo.countries"],
            is_cached=True,
        )
        fake_registry("geo.admin2", distribution="remote", is_cached=False)
        fake_registry("geo.countries")

        resolved = module_catalog._resolve_requested_module_paths(None)
        assert set(resolved) == {"geo.admin1", "geo.countries"}


@pytest.mark.requires_remote_data
def test_auto_resolver_with_only_admin1_downloaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end repro of the 0.1.0 bug: download exactly one remote tier
    into a fresh cache, then Resolver.auto() must work and resolve through it.
    """
    import resolvekit
    from resolvekit.core.config import _reset_config

    _reset_config()
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("RESOLVEKIT_AUTO_DOWNLOAD", "1")
    try:
        resolvekit.download("geo.admin1")
        result = resolvekit.resolve("Bavaria", as_result=True)
        assert result.entity_id is not None
    finally:
        _reset_config()
