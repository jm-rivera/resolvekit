"""Compose parser behaviour without loading concrete packs at import time."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from resolvekit.core.registry import ParsePolicy

if TYPE_CHECKING:
    from resolvekit.core.parse.link import ParseBackend
    from resolvekit.core.registry import DomainPack
    from resolvekit.core.util.normalization import TextNormalizer


def parse_policy_for(backend: ParseBackend, pack_id: str) -> ParsePolicy:
    """Use a supplied policy or adapt a backend using the original protocol."""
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
    """Compose the effective normalizer with an optional pack policy."""
    profile = getattr(normalizer, "_profile", None)
    policy = getattr(pack, "parse_policy", None)
    if not isinstance(policy, ParsePolicy):
        from resolvekit.packs.geo.pack import _GEO_PARSE_POLICY

        if pack_id == "geo":
            policy = _GEO_PARSE_POLICY
        else:
            if pack_id == "org" and profile is None:
                from resolvekit.packs.org.pack import ORG_NORMALIZATION_PROFILE

                profile = ORG_NORMALIZATION_PROFILE
            # A pack without a policy takes the geo index prefixes, so geo type hints
            # scope its store too.
            return ParsePolicy(
                profile=profile if profile is not None else _GEO_PARSE_POLICY.profile,
                index_prefixes=_GEO_PARSE_POLICY.index_prefixes,
            )
    if profile is None or profile is policy.profile:
        return policy
    return replace(policy, profile=profile)
