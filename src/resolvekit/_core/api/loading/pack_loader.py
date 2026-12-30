"""Pack instantiation and feature-schema validation helpers.

These are pure functions used during ``Resolver`` construction to turn
loaded datapack metadata into live ``DomainPack`` instances.
"""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from functools import partial
from typing import TYPE_CHECKING, Any

from resolvekit._core.catalogue.inputs import ArtifactUse, observe_artifacts
from resolvekit._core.datapack import LoadedDataPack
from resolvekit._core.errors import IncompatibleFeatureSchemaError
from resolvekit._core.linking import Normalizer
from resolvekit._core.registry import (
    ArtifactRules,
    DomainPack,
    _builtin_pack_type,
    get_pack_factory,
)
from resolvekit._core.util.normalization import NormalizationProfile
from resolvekit.capabilities import FuzzyMatching
from resolvekit.capabilities._compiler import (
    CompiledCapabilities,
    DomainAvailability,
    DomainPlan,
)

if TYPE_CHECKING:
    from resolvekit._core.api.loading.store_builder import _DomainStores
    from resolvekit.capabilities._profile import Availability

_DOMAIN_ARTIFACT_PARAMS: dict[str, str] = {
    "calibrator": "calibrator_path",
    "model": "model_path",
}

# The parameters that take a list of spelling dictionaries.
_SPELLING_PARAMS = (
    "symspell_dict_paths_small",
    "symspell_dict_paths_large",
    "symspell_dict_paths",
)


def _create_pack_instance(
    pack_factory: type,
    loaded: Any,
    all_loaded: Sequence[LoadedDataPack] | None = None,
    overlays: Sequence[LoadedDataPack] = (),
) -> Any:
    """Create pack instance, passing artifact paths for accepted parameters.

    This allows custom pack factories to work without requiring them to
    accept any particular parameter.

    The ``artifact_rules`` of the pack, which a subclass inherits, name the
    parameter for each spelling dictionary. Without rules, or if the factory does
    not accept that parameter, the dictionary goes to the first of
    ``_SPELLING_PARAMS`` that the factory declares. A factory that takes only
    ``symspell_dict_path`` gets the dictionary of *loaded*, and none of an overlay.

    *overlays* add spelling dictionaries only. The scoring files come from
    *all_loaded*.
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

    declared = [name for name in _SPELLING_PARAMS if name in sig.parameters]
    rules = getattr(pack_factory, "artifact_rules", None)
    named = rules.spelling_parameter if isinstance(rules, ArtifactRules) else None

    kwargs: dict[str, Any] = dict.fromkeys(declared)
    for pack in (*(all_loaded or [loaded]), *overlays):
        path = pack.artifact_path("symspell")
        choices = [named(pack.module_id)] if named is not None else []
        parameter = next(filter(_accepts, [*choices, *declared]), None)
        if path is not None and parameter is not None:
            kwargs[parameter] = [*(kwargs.get(parameter) or ()), str(path)]
    # ``**kwargs`` of a pack with rules takes the parameters that the rules name.
    single = "symspell_dict_path"
    if not declared and (
        single in sig.parameters or (named is None and _accepts(single))
    ):
        path = loaded.artifact_path("symspell")
        kwargs[single] = str(path) if path else None

    # Unlike the SymSpell dictionaries, these artifacts are one per domain, so
    # the first loaded pack that has one gives it.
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
    rules: ArtifactRules, domain: _DomainStores, plan: DomainPlan
) -> list[ArtifactUse]:
    """Choose the constructor argument for each data file that the plan uses.

    The scoring files come from the bases only. Overlays add spelling dictionaries.
    """
    if rules.spelling_parameter is None:
        return []
    uses = []
    for role, parameter in _DOMAIN_ARTIFACT_PARAMS.items():
        for pack in domain.bases:
            if pack.artifact_path(role) is not None:
                uses.append(ArtifactUse(pack, role, parameter))
                break
    if plan.includes(FuzzyMatching):
        uses += [
            ArtifactUse(pack, "symspell", rules.spelling_parameter(pack.module_id))
            for pack in domain.packs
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
    from resolvekit._core.engine.suggest_rank import FUZZY_AUTO_MAX_NAMES
    from resolvekit._core.store.merging import bounded_merged_suggest_name_count

    facts = {}
    for key, factory in factories.items():
        domain = domains[key]
        readers = domain.readers
        fts = {reader.has_full_text_index for reader in readers}
        spelling = _coverage(
            {
                path is not None and path.is_file()
                for pack in domain.packs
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
            uses = _bind_artifacts(rules, domain, plan)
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
            pack = _create_pack_instance(
                pack_factory,
                loaded,
                all_loaded=domain.bases,
                overlays=domain.overlay_packs,
            )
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
