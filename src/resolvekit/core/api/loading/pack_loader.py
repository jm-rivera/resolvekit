"""Pack instantiation and feature-schema validation helpers.

These are pure functions used during ``Resolver`` construction to turn
loaded datapack metadata into live ``DomainPack`` instances.
"""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from contextlib import ExitStack
from functools import partial
from typing import TYPE_CHECKING, Any

from resolvekit.capabilities import FuzzyMatching
from resolvekit.capabilities._compiler import (
    CompiledCapabilities,
    DomainAvailability,
    DomainPlan,
)
from resolvekit.core.catalogue.inputs import ArtifactUse, observe_artifacts
from resolvekit.core.datapack import LoadedDataPack
from resolvekit.core.errors import IncompatibleFeatureSchemaError
from resolvekit.core.linking import Normalizer
from resolvekit.core.registry import DomainPack, get_pack_factory
from resolvekit.core.util.normalization import NormalizationProfile

if TYPE_CHECKING:
    from resolvekit.capabilities._profile import Availability
    from resolvekit.core.api.loading.store_builder import _DomainStores

_DOMAIN_ARTIFACT_PARAMS: dict[str, str] = {
    "calibrator": "calibrator_path",
    "model": "model_path",
}


def _create_pack_instance(
    pack_factory: type,
    loaded: Any,
    all_loaded: Sequence[LoadedDataPack] | None = None,
) -> Any:
    """Create pack instance, passing artifact paths for accepted parameters.

    This allows custom pack factories to work without requiring them to
    accept any particular parameter. Built-in packs (geo, org) accept
    symspell_dict_path and calibrator_path for optional artifact loading.

    When *all_loaded* contains multiple modules for the same domain and the
    factory accepts ``symspell_dict_paths_small`` / ``symspell_dict_paths_large``
    (the split-index API), dictionaries are partitioned by module ID into the
    SMALL group (countries, admin1, regions, continents, continental unions) and
    the LARGE group (admin2-5, cities).  Each group gets its own lazily-built
    SymSpell index at full params (prefix_length=7, max_edit_distance=2) so
    country-tier recall is independent of whether large-tier data is loaded.

    Falls back to the legacy ``symspell_dict_paths`` (plural) or scalar
    ``symspell_dict_path`` when the factory does not declare the split-index
    parameters.
    """
    try:
        sig = inspect.signature(pack_factory)
    except (ValueError, TypeError):
        return pack_factory()

    has_var_keyword = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )

    def _accepts(param_name: str) -> bool:
        if has_var_keyword:
            return True
        param = sig.parameters.get(param_name)
        return param is not None and param.kind != inspect.Parameter.POSITIONAL_ONLY

    kwargs: dict[str, Any] = {}

    # -- SymSpell wiring: split-index API (preferred) or legacy scalar/plural --
    has_split_params = (
        "symspell_dict_paths_small" in sig.parameters
        or "symspell_dict_paths_large" in sig.parameters
    )
    has_plural_param = "symspell_dict_paths" in sig.parameters

    if has_split_params and all_loaded:
        # Partition loaded modules into SMALL and LARGE groups by module ID.
        large_tier_ids: frozenset[str] = getattr(
            pack_factory, "_LARGE_TIER_MODULE_IDS", frozenset()
        )
        small_paths: list[str] = []
        large_paths: list[str] = []
        for ld in all_loaded:
            p = ld.artifact_path("symspell")
            if p is None:
                continue
            path_str = str(p)
            if ld.module_id in large_tier_ids:
                large_paths.append(path_str)
            else:
                small_paths.append(path_str)
        if _accepts("symspell_dict_paths_small"):
            kwargs["symspell_dict_paths_small"] = small_paths if small_paths else None
        if _accepts("symspell_dict_paths_large"):
            kwargs["symspell_dict_paths_large"] = large_paths if large_paths else None
    elif all_loaded and len(all_loaded) > 1 and has_plural_param:
        # Legacy: merge all into one list (no split).
        paths = [
            str(p)
            for ld in all_loaded
            if (p := ld.artifact_path("symspell")) is not None
        ]
        kwargs["symspell_dict_paths"] = paths if paths else None
    elif _accepts("symspell_dict_path"):
        path = loaded.artifact_path("symspell")
        kwargs["symspell_dict_path"] = str(path) if path else None

    # -- Domain-level artifacts (calibrator, model, etc.: one per domain) --
    # These are NOT per-module like symspell — scan all loaded packs and take
    # the first one found.
    packs_to_scan = all_loaded if all_loaded is not None else [loaded]
    for artifact_key, param_name in _DOMAIN_ARTIFACT_PARAMS.items():
        if not _accepts(param_name):
            continue
        for ld in packs_to_scan:
            p = ld.artifact_path(artifact_key)
            if p is not None:
                kwargs[param_name] = str(p)
                break

    return pack_factory(**kwargs) if kwargs else pack_factory()


def _validate_feature_schema(pack: DomainPack, loaded: LoadedDataPack) -> None:
    """Validate feature schema version compatibility between pack and datapack."""
    extractor = pack.feature_extractor
    if extractor is None or not hasattr(extractor, "schema_version"):
        return  # No extractor or no version declared -- skip

    datapack_version = loaded.metadata.feature_schema_version
    if datapack_version is None:
        return  # No version in metadata -- skip

    extractor_version = extractor.schema_version
    if extractor_version is None:
        return

    if datapack_version == extractor_version:
        return
    raise IncompatibleFeatureSchemaError(
        pack_id=pack.pack_id,
        datapack_version=datapack_version,
        extractor_version=extractor_version,
    )


def _builtin_paths(
    factory: type,
    domain: _DomainStores,
    plan: DomainPlan,
    uses: list[ArtifactUse],
) -> dict[str, str | list[str]]:
    """Bind the selected artifacts for built-ins without probing signatures."""
    from resolvekit.packs.custom import GenericPack
    from resolvekit.packs.geo import GeoPack

    paths: dict[str, str | list[str]] = {}
    bases = domain.bases
    key = bases[0].pack_id
    if factory is GenericPack:
        return paths
    for role, parameter in _DOMAIN_ARTIFACT_PARAMS.items():
        for pack in bases:
            if (path := pack.artifact_path(role)) is not None:
                uses.append(ArtifactUse(pack, role, parameter))
                paths[parameter] = str(path)
                break
    if plan.includes(FuzzyMatching):
        if key == "geo":
            for pack in bases:
                if (path := pack.artifact_path("symspell")) is not None:
                    tier = (
                        "large"
                        if pack.module_id in GeoPack._LARGE_TIER_MODULE_IDS
                        else "small"
                    )
                    parameter = f"symspell_dict_paths_{tier}"
                    group = paths.setdefault(parameter, [])
                    assert isinstance(group, list)
                    uses.append(ArtifactUse(pack, "symspell", parameter))
                    group.append(str(path))
        else:
            for pack in bases:
                if (path := pack.artifact_path("symspell")) is not None:
                    group = paths.setdefault("symspell_dict_paths", [])
                    assert isinstance(group, list)
                    uses.append(ArtifactUse(pack, "symspell", "symspell_dict_paths"))
                    group.append(str(path))
    return paths


def _coverage(present: set[bool]) -> Availability:
    if len(present) > 1:
        return "partial"
    return "available" if True in present else "unavailable"


def _domain_availability(
    domains: dict[str, _DomainStores],
    factories: dict[str, type],
) -> dict[str, DomainAvailability]:
    """Bind declarations to facts already known at store open."""
    from resolvekit.core.engine.suggest_rank import FUZZY_AUTO_MAX_NAMES
    from resolvekit.core.store.merging import bounded_merged_suggest_name_count
    from resolvekit.packs.custom import GenericPack
    from resolvekit.packs.geo import GeoPack
    from resolvekit.packs.org import OrgPack

    builtins = {"geo": GeoPack, "org": OrgPack}

    facts = {}
    for key, factory in factories.items():
        domain = domains[key]
        readers = domain.readers
        fts = {reader.has_full_text_index for reader in readers}
        facts[key] = DomainAvailability(
            fts=_coverage(fts),
            supports_selection=factory is GenericPack or factory is builtins.get(key),
            spelling=_coverage(
                {
                    path is not None and path.is_file()
                    for pack in (
                        domain.bases[:1] if factory is GenericPack else domain.bases
                    )
                    for path in [pack.artifact_path("symspell")]
                }
            ),
            count_fuzzy_names=(
                partial(
                    bounded_merged_suggest_name_count,
                    domain.base_store,
                    domain.overlays,
                    limit=FUZZY_AUTO_MAX_NAMES + 1,
                )
                if factory is GenericPack
                else None
            ),
            code_systems=frozenset(
                system for reader in readers for system in reader.code_systems()
            ),
            code_systems_complete=True,
        )
    return facts


def _apply_threshold(domain: str, pack: DomainPack, threshold: float) -> None:
    """Set the declared floor on a pack that owns its other matching rules."""
    from resolvekit.core.engine.decision import ThresholdDecisionPolicy

    policy = pack.decision_policy
    if not isinstance(policy, ThresholdDecisionPolicy):
        raise ValueError(
            f"Domain {domain!r} has no decision policy that accepts a "
            "ConfidenceThreshold"
        )
    policy.confidence_threshold = threshold


def _factories(domains: dict[str, _DomainStores]) -> dict[str, type]:
    return {
        key: factory
        for key in domains
        if (factory := get_pack_factory(key)) is not None
    }


def _create_pack_instances(
    domains: dict[str, _DomainStores],
    *,
    factories: dict[str, type] | None = None,
    compiled: CompiledCapabilities | None = None,
    apply_threshold: bool = True,
    artifacts: list[ArtifactUse] | None = None,
    source_cleanup: ExitStack | None = None,
) -> tuple[
    dict[str, DomainPack], dict[str, NormalizationProfile], dict[str, Normalizer]
]:
    """Create pack instances and extract normalizers."""
    available_packs: dict[str, DomainPack] = {}
    pack_profiles: dict[str, NormalizationProfile] = {}
    pack_normalizers_for_merge: dict[str, Normalizer] = {}

    if factories is None:
        factories = _factories(domains)
    for pack_id, pack_factory in factories.items():
        domain = domains[pack_id]
        loaded = domain.bases[0]
        plan = compiled.plans[pack_id] if compiled is not None else None
        if plan is not None and not plan.opaque_default:
            used: list[ArtifactUse] = []
            paths = _builtin_paths(pack_factory, domain, plan, used)
            with observe_artifacts(used):
                if plan.sources:
                    pack = pack_factory(plan=plan, cleanup=source_cleanup, **paths)
                else:
                    pack = pack_factory(plan=plan, **paths)
            if artifacts is not None:
                artifacts.extend(used)
        else:
            pack = _create_pack_instance(pack_factory, loaded, all_loaded=domain.bases)
            if apply_threshold and plan is not None and plan.threshold is not None:
                _apply_threshold(pack_id, pack, plan.threshold)
        _validate_feature_schema(pack, loaded)
        available_packs[pack_id] = pack

        if pack.normalization_profile is not None:
            pack_profiles[pack_id] = pack.normalization_profile
        if pack.merge_normalizer is not None:
            pack_normalizers_for_merge[pack_id] = pack.merge_normalizer

    return available_packs, pack_profiles, pack_normalizers_for_merge
