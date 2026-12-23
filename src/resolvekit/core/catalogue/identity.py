"""Canonical identity of an opened, verified resolver."""

from __future__ import annotations

import hashlib
import json
import platform
import sqlite3
import sys
import unicodedata
from collections.abc import Sequence
from dataclasses import asdict
from functools import cache, cached_property
from importlib.metadata import PackageNotFoundError, version
from inspect import getattr_static
from pathlib import Path
from typing import TYPE_CHECKING, Any

from resolvekit.core.errors_base import FingerprintError
from resolvekit.core.util.normalization import TextNormalizer
from resolvekit.core.util.sentinel import SentinelBlocklist

if TYPE_CHECKING:
    from resolvekit.core.api.resolver import Resolver


def canonical_json(value: Any) -> bytes:
    """Encode semantic values without paths, ordering ambiguity or NaNs."""
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _number(value: float | None) -> float | None:
    """Give 5 and 5.0 one encoding, as options reopened from JSON are floats."""
    return None if value is None else float(value)


def _version(distribution: str) -> str | None:
    try:
        return version(distribution)
    except PackageNotFoundError:
        return None


@cache
def _implementation_identity() -> dict[str, Any]:
    """Identify the trusted resolver implementation and runtime dependencies."""
    source = Path(__file__).resolve().parents[2]
    roots = ("core", "shared", "packs", "capabilities", "calibration")
    paths = sorted(path for root in roots for path in (source / root).rglob("*.py"))
    files = [
        (
            path.relative_to(source).as_posix(),
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        for path in paths
    ]
    return {
        "source": hashlib.sha256(canonical_json(files)).hexdigest(),
        # Python patch releases keep the language and bytecode stable but can change
        # SQLite and Unicode, so those two are recorded separately.
        "python": [platform.python_implementation(), *sys.version_info[:2]],
        "sqlite": sqlite3.sqlite_version,
        "unicode": unicodedata.unidata_version,
        "packages": {
            name: _version(name)
            for name in (
                "resolvekit",
                "pydantic",
                "pydantic-core",
                "rapidfuzz",
                "symspellpy",
                "editdistpy",
                "ahocorasick-rs",
            )
        },
    }


def implementation_identity() -> dict[str, Any]:
    """Verify shipped auxiliary rules and identify trusted dependencies."""
    from resolvekit.core.parse.denylist import denylist_identity
    from resolvekit.core.parse.spelling import spelling_exclusions_identity
    from resolvekit.packs.geo.sources.optional_phrase import optional_phrases_identity

    return {
        **_implementation_identity(),
        "parse_denylist": denylist_identity(),
        "parse_spelling_exclusions": spelling_exclusions_identity(),
        "geo_optional_phrases": optional_phrases_identity(),
    }


def verify_pack_types(pack_types: dict[str, type]) -> dict[str, str]:
    """Require concrete built-ins until extension identities can be resolved."""
    from resolvekit.packs.custom import GenericPack
    from resolvekit.packs.geo import GeoPack
    from resolvekit.packs.org import OrgPack

    known = {"custom": GenericPack, "geo": GeoPack, "org": OrgPack}
    for domain, pack_type in pack_types.items():
        if pack_type is not known.get(domain):
            raise FingerprintError(
                f"Cannot identify the implementation of domain {domain!r}"
            )
    return {domain: pack_type.__qualname__ for domain, pack_type in pack_types.items()}


def verify_registered_pack_types(domains: Sequence[str]) -> None:
    """Resolve only built-ins before a verified peer executes pack factories."""
    from resolvekit.core.registry import _ensure_builtin_factories, get_pack_factory

    _ensure_builtin_factories()
    factories = {}
    for domain in domains:
        factory = get_pack_factory(domain)
        if factory is None:
            raise FingerprintError(f"Unknown catalogue domain {domain!r}")
        factories[domain] = factory
    verify_pack_types(factories)


def _verify_resolver_type(resolver: Resolver) -> None:
    from resolvekit.core.api.resolver import Resolver

    resolver_type = type(resolver)
    missing = object()
    for name in ("__delattr__", "__getattr__", "__getattribute__", "__setattr__"):
        if getattr_static(resolver_type, name, missing) is not getattr_static(
            Resolver, name, missing
        ):
            raise FingerprintError(
                f"Cannot identify custom resolver behavior in {name}"
            )

    instance_members = vars(resolver)
    for name, member in vars(Resolver).items():
        # Class methods select construction paths and preserve subclass dispatch.
        if not (callable(member) or isinstance(member, (property, cached_property))):
            continue
        if getattr_static(resolver_type, name, missing) is not member or (
            name in instance_members and not isinstance(member, cached_property)
        ):
            raise FingerprintError(
                f"Cannot identify custom resolver behavior in {name}"
            )


def _policy_identity(resolver: Resolver) -> dict[str, Any]:
    normalizer = resolver._normalizer
    if type(normalizer) is not TextNormalizer:
        raise FingerprintError("Cannot identify a custom text normalizer")
    sentinels = resolver._sentinel_blocklist
    if sentinels is not None and type(sentinels) is not SentinelBlocklist:
        raise FingerprintError("Cannot identify a custom sentinel policy")
    options = resolver._open_options()
    if not isinstance(options.trace, bool):
        raise FingerprintError("Cannot identify a caller-supplied trace sink")
    return {
        "routing": options.routing_mode,
        "max_query_length": options.max_query_length,
        "default_timeout": _number(options.default_timeout),
        "output": asdict(resolver._output_spec)
        if resolver._output_spec is not None
        else None,
        "normalization": normalizer._profile.model_dump(mode="json"),
        "domain_normalization": {
            domain: profile.model_dump(mode="json")
            for domain, profile in resolver._pack_profiles.items()
        },
        "sentinels": sorted(sentinels._blocked) if sentinels is not None else None,
    }


def _store_identity(resolver: Resolver) -> list[str]:
    """Verify actual store bytes, including any composed SQLite generation."""
    readers = resolver._readers
    if not readers:
        raise FingerprintError("Cannot verify the stores used by this resolver")
    digests = []
    for reader in readers:
        if reader._snapshot is None:
            raise FingerprintError(
                "Cannot verify an unobserved SQLite store generation"
            )
        reader._snapshot.assert_unchanged()
        digests.append(reader._snapshot.digest)
    return digests


def fingerprint(resolver: Resolver) -> str:
    """Verify live data generations, then identify the resulting resolver."""
    if resolver._closed:
        raise FingerprintError("Cannot identify a closed resolver")
    selection = resolver._selection
    compiled = resolver._compiled
    if not selection.bases or compiled is None:
        raise FingerprintError(
            "Cannot identify a resolver opened from an injected runner"
        )
    if compiled.opaque_sources:
        names = ", ".join(compiled.opaque_sources)
        raise FingerprintError(f"Cannot identify opaque source bindings: {names}")
    try:
        _verify_resolver_type(resolver)
        for pack in selection.packs:
            pack.assert_unchanged()
            if pack.metadata.byod_missing_declared_id:
                raise FingerprintError("The catalogue has missing or null declared IDs")
        artifacts = []
        for use in resolver._artifact_uses:
            file = use.file
            file.assert_attested()
            artifacts.append((use.pack.module_id, use.role, use.parameter, file.digest))
        value = {
            "format": 1,
            "bases": [pack.content.model_dump(mode="json") for pack in selection.bases],
            "overlays": [
                pack.content.model_dump(mode="json") for pack in selection.overlays
            ],
            "artifacts": artifacts,
            "plan": compiled.identity,
            "decisions": {
                domain: (_number(profile.confidence_threshold), profile.score_basis)
                for domain, profile in resolver.profile.domains.items()
            },
            "policies": _policy_identity(resolver),
            "stores": _store_identity(resolver),
            "packs": verify_pack_types(resolver._pack_types),
            "implementation": implementation_identity(),
        }
        return "sha256:" + hashlib.sha256(canonical_json(value)).hexdigest()
    except (OSError, ValueError, TypeError) as exc:
        raise FingerprintError(f"Cannot verify the effective catalogue: {exc}") from exc
