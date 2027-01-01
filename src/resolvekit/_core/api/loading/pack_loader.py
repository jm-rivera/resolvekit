"""Creates the domain packs of a resolver."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any, Final

from resolvekit._core.catalogue.inputs import ArtifactUse, observe_artifacts
from resolvekit._core.linking import Normalizer
from resolvekit._core.registry import (
    DomainPack,
    _builtin_pack_type,
    get_pack_factory,
)
from resolvekit._core.util.normalization import NormalizationProfile
from resolvekit.capabilities._compiler import CompiledCapabilities, DomainAvailability

if TYPE_CHECKING:
    from resolvekit._core.api.loading.store_builder import _DomainStores

_CALIBRATOR: Final = "calibrator_path"


def _takes(factory: type, parameter: str) -> bool:
    """Whether the constructor of a pack has a parameter, or passes it to its base."""
    for one in factory.__mro__:
        if "__init__" not in vars(one):
            continue
        parameters = inspect.signature(one.__init__).parameters
        if parameter in parameters:
            return True
        if all(
            p.kind is not inspect.Parameter.VAR_KEYWORD for p in parameters.values()
        ):
            return False
    return False


def _domain_availability(
    domains: dict[str, _DomainStores], factories: dict[str, type]
) -> dict[str, DomainAvailability]:
    """Return what is known of each domain before its pack is created."""
    return {
        key: DomainAvailability(
            supports_selection=_takes(factory, "methods"),
            code_systems=domains[key].code_systems(),
            code_systems_complete=True,
        )
        for key, factory in factories.items()
    }


def _factories(domains: dict[str, _DomainStores]) -> dict[str, type]:
    """Select each domain's pack type. An unregistered domain gets the generic one."""
    return {key: get_pack_factory(key) or _builtin_pack_type(key) for key in domains}


def _calibrator_of(domain: _DomainStores) -> list[ArtifactUse]:
    """Return the calibrator of a domain, which the first base that has one gives."""
    return [
        ArtifactUse(pack, "calibrator", _CALIBRATOR)
        for pack in domain.bases
        if pack.artifact_path("calibrator") is not None
    ][:1]


def _create_pack_instances(
    domains: dict[str, _DomainStores],
    *,
    factories: dict[str, type],
    compiled: CompiledCapabilities,
    artifacts: list[ArtifactUse],
) -> tuple[
    dict[str, DomainPack], dict[str, NormalizationProfile], dict[str, Normalizer]
]:
    """Create the packs, and return them with their normalizers.

    The files that they read are added to *artifacts*.
    """
    available_packs: dict[str, DomainPack] = {}
    pack_profiles: dict[str, NormalizationProfile] = {}
    pack_normalizers_for_merge: dict[str, Normalizer] = {}
    for pack_id, factory in factories.items():
        uses = _calibrator_of(domains[pack_id]) if _takes(factory, _CALIBRATOR) else []
        arguments: dict[str, Any] = {
            use.parameter: str(use.pack.artifact_path(use.role)) for use in uses
        }
        if _takes(factory, "domain"):
            arguments["domain"] = pack_id
        if _takes(factory, "methods"):
            arguments["methods"] = compiled.plans[pack_id].methods
        with observe_artifacts(uses):
            pack = factory(**arguments)
        artifacts.extend(uses)
        available_packs[pack_id] = pack
        if pack.normalization_profile is not None:
            pack_profiles[pack_id] = pack.normalization_profile
        if pack.merge_normalizer is not None:
            pack_normalizers_for_merge[pack_id] = pack.merge_normalizer
    return available_packs, pack_profiles, pack_normalizers_for_merge
