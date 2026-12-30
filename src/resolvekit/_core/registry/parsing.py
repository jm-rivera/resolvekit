"""Compose parser behaviour without loading concrete packs at import time."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from resolvekit._core.registry import ParsePolicy, pack_type_for
from resolvekit._core.util.normalization import NormalizationProfile

if TYPE_CHECKING:
    from resolvekit._core.registry import DomainPack
    from resolvekit._core.util.normalization import TextNormalizer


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
