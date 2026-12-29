"""Pack instantiation and feature-schema validation helpers.

These are pure functions used during ``Resolver`` construction to turn
loaded datapack metadata into live ``DomainPack`` instances.
"""

from __future__ import annotations

import inspect
from collections.abc import Sequence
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
from resolvekit.core.registry import (
    ArtifactRules,
    DomainPack,
    _builtin_pack_type,
    get_pack_factory,
)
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
    accept any particular parameter.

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
        # A subclass of a built-in pack keeps the partition of its parent.
        rules = getattr(pack_factory, "artifact_rules", None)
        parameter_for = (
            rules.spelling_parameter if isinstance(rules, ArtifactRules) else None
        )
        small_paths: list[str] = []
        large_paths: list[str] = []
        for ld in all_loaded:
            p = ld.artifact_path("symspell")
            if p is None:
                continue
            path_str = str(p)
            if (
                parameter_for is not None
                and parameter_for(ld.module_id) == "symspell_dict_paths_large"
            ):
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


def _artifact_rules(factory: type, domain: str) -> ArtifactRules | None:
    """Return the rules that a pack type itself declares, if it serves the domain."""
    rules = vars(factory).get("artifact_rules")
    if isinstance(rules, ArtifactRules) and rules.domain in (None, domain):
        return rules
    return None


def _bind_artifacts(
    rules: ArtifactRules, bases: Sequence[LoadedDataPack], plan: DomainPlan
) -> list[ArtifactUse]:
    """Choose the constructor argument for each data file that the plan uses."""
    if rules.spelling_parameter is None:
        return []
    uses = []
    for role, parameter in _DOMAIN_ARTIFACT_PARAMS.items():
        for pack in bases:
            if pack.artifact_path(role) is not None:
                uses.append(ArtifactUse(pack, role, parameter))
                break
    if plan.includes(FuzzyMatching):
        uses += [
            ArtifactUse(pack, "symspell", rules.spelling_parameter(pack.module_id))
            for pack in bases
            if pack.artifact_path("symspell") is not None
        ]
    return uses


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

    facts = {}
    for key, factory in factories.items():
        domain = domains[key]
        readers = domain.readers
        fts = {reader.has_full_text_index for reader in readers}
        spelling = _coverage(
            {
                path is not None and path.is_file()
                for pack in domain.bases
                for path in [pack.artifact_path("symspell")]
            }
        )
        rules = _artifact_rules(factory, key)
        fuzzy = rules.fuzzy_retrieval if rules is not None else None
        facts[key] = DomainAvailability(
            fts=_coverage(fts),
            supports_selection=rules is not None,
            fuzzy_retrieval=fuzzy[spelling] if fuzzy is not None else None,
            count_fuzzy_names=(
                partial(
                    bounded_merged_suggest_name_count,
                    domain.base_store,
                    domain.overlays,
                    limit=FUZZY_AUTO_MAX_NAMES + 1,
                )
                if rules is not None and fuzzy is None
                else None
            ),
            code_systems=domain.code_systems(),
            code_systems_complete=True,
        )
    return facts


def _factories(domains: dict[str, _DomainStores]) -> dict[str, type]:
    """Select each domain's pack type. An unregistered domain gets the generic one."""
    return {key: get_pack_factory(key) or _builtin_pack_type(key) for key in domains}


def _create_pack_instances(
    domains: dict[str, _DomainStores],
    *,
    factories: dict[str, type] | None = None,
    compiled: CompiledCapabilities | None = None,
    artifacts: list[ArtifactUse] | None = None,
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
        rules = _artifact_rules(pack_factory, pack_id)
        if plan is not None and rules is not None:
            uses = _bind_artifacts(rules, domain.bases, plan)
            arguments: dict[str, Any] = {} if rules.domain else {"domain": pack_id}
            for use in uses:
                path = str(use.pack.artifact_path(use.role))
                if use.role == "symspell":
                    arguments.setdefault(use.parameter, []).append(path)
                else:
                    arguments[use.parameter] = path
            with observe_artifacts(uses):
                pack = pack_factory(plan=plan, **arguments)
            if artifacts is not None:
                artifacts.extend(uses)
        else:
            pack = _create_pack_instance(pack_factory, loaded, all_loaded=domain.bases)
        # The generic pack reads no stored features, so data for an unregistered
        # domain can declare a schema of its own.
        if get_pack_factory(pack_id) is not None:
            _validate_feature_schema(pack, loaded)
        available_packs[pack_id] = pack

        if pack.normalization_profile is not None:
            pack_profiles[pack_id] = pack.normalization_profile
        if pack.merge_normalizer is not None:
            pack_normalizers_for_merge[pack_id] = pack.merge_normalizer

    return available_packs, pack_profiles, pack_normalizers_for_merge
