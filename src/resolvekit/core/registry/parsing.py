"""Compose parser behaviour without loading concrete packs at import time."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from resolvekit.core.registry import ParsePolicy, pack_type_for
from resolvekit.core.util.normalization import NormalizationProfile

if TYPE_CHECKING:
    from resolvekit.core.parse.link import ParseBackend
    from resolvekit.core.registry import DomainPack
    from resolvekit.core.util.normalization import TextNormalizer


def parse_policy_for(backend: ParseBackend, pack_id: str) -> ParsePolicy:
    """Return the parse policy of a pack, with the normalizer of the backend."""
    get_policy = getattr(backend, "_parse_policy_for", None)
    if callable(get_policy):
        return get_policy(pack_id)

    normalizer = getattr(backend, "pack_normalizers", {}).get(pack_id)
    return _resolve_parse_policy(pack_id, normalizer)


def _resolve_parse_policy(
    pack_id: str,
    normalizer: TextNormalizer | None,
    pack: DomainPack | None = None,
) -> ParsePolicy:
    """Apply the resolver's normalizer to the policy that the pack declares."""
    profile = getattr(normalizer, "_profile", None)
    declared = pack if pack is not None else pack_type_for(pack_id)
    policy = getattr(declared, "parse_policy", None)
    if not isinstance(policy, ParsePolicy):
        policy = ParsePolicy(profile=NormalizationProfile())
    if profile is None or profile is policy.profile:
        return policy
    return replace(policy, profile=profile)
