"""Canonical identity of an opened, verified resolver."""

from __future__ import annotations

import hashlib
import json
import platform
import sqlite3
import sys
import unicodedata
from collections.abc import Collection, Iterable, Sequence
from functools import cache, cached_property
from importlib.metadata import PackageNotFoundError, version
from inspect import getattr_static
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

from resolvekit.capabilities._declarations import check_class_names, settings_of
from resolvekit.core.errors_base import FingerprintError, ResolverClosedError
from resolvekit.core.registry import ParsePolicy
from resolvekit.core.util.normalization import TextNormalizer
from resolvekit.core.util.sentinel import SentinelBlocklist

if TYPE_CHECKING:
    from resolvekit.capabilities._compiler import CompiledCapabilities
    from resolvekit.core.api.resolver import Resolver

_SOURCE = Path(__file__).resolve().parents[2]


class ImplementationIdentity(BaseModel):
    """The runtime and the parts of the package that a resolver's answers use."""

    model_config = ConfigDict(strict=True, extra="forbid")

    versions: dict[str, str | None]
    code: dict[str, str]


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
def _versions() -> dict[str, str | None]:
    """Identify the interpreter, its libraries and the installed packages."""
    python = ".".join(map(str, sys.version_info[:2]))
    return {
        # Python patch releases keep the language and bytecode stable but can change
        # SQLite and Unicode, so those two are recorded separately.
        "python": f"{platform.python_implementation()} {python}",
        "sqlite": sqlite3.sqlite_version,
        "unicode": unicodedata.unidata_version,
        **{
            name: _version(name)
            for name in (
                "resolvekit",
                "pydantic",
                "pydantic-core",
                "rapidfuzz",
                "symspellpy",
                "editdistpy",
            )
        },
    }


@cache
def _code_digests(source: Path) -> dict[str, str]:
    """Digest each pack directory, and all other matching code as ``shared``."""
    parts: dict[str, list[tuple[str, str]]] = {"shared": []}
    for root in ("calibration", "capabilities", "core", "packs", "shared"):
        for path in sorted((source / root).rglob("*")):
            name = path.relative_to(source)
            # Compiled files and placeholders depend on how the package was installed.
            if (
                "__pycache__" in name.parts
                or name.name.startswith(".")
                or not path.is_file()
            ):
                continue
            in_pack = root == "packs" and len(name.parts) > 2
            parts.setdefault(name.parts[1] if in_pack else "shared", []).append(
                (name.as_posix(), hashlib.sha256(path.read_bytes()).hexdigest())
            )
    return {
        part: hashlib.sha256(canonical_json(files)).hexdigest()
        for part, files in parts.items()
    }


def _code_parts(domains: Iterable[str]) -> set[str]:
    """Name the parts of the package that run for these domains."""
    pack_types = _builtin_pack_types()
    # A domain that is not built in runs the generic pack.
    packs = {domain if domain in pack_types else "custom" for domain in domains}
    parts = {"shared", *packs}
    # parse() applies the geo policy to a pack that does not declare its own.
    if any(
        not isinstance(getattr(pack_types[pack], "parse_policy", None), ParsePolicy)
        for pack in packs
    ):
        parts.add("geo")
    return parts


def implementation_identity(domains: Collection[str]) -> ImplementationIdentity:
    """Identify the runtime and the code that these domains use."""
    from resolvekit.core.groups.catalogue import catalogue_identity
    from resolvekit.core.parse.denylist import denylist_identity
    from resolvekit.core.parse.spelling import spelling_exclusions_identity

    digests = _code_digests(_SOURCE)
    return ImplementationIdentity(
        versions=_versions(),
        code={
            **{part: digests[part] for part in sorted(_code_parts(domains))},
            "groups": catalogue_identity(),
            "parse_denylist": denylist_identity(),
            "parse_spelling_exclusions": spelling_exclusions_identity(),
        },
    )


def _builtin_pack_types() -> dict[str, type]:
    """Map each built-in domain, named after its directory in packs/, to its type."""
    from resolvekit.packs.custom import GenericPack
    from resolvekit.packs.geo import GeoPack
    from resolvekit.packs.org import OrgPack

    return {"custom": GenericPack, "geo": GeoPack, "org": OrgPack}


def verify_pack_types(pack_types: dict[str, type]) -> dict[str, str]:
    """Require concrete built-ins until extension identities can be resolved.

    A domain that is not built in must use the generic pack.
    """
    known = _builtin_pack_types()
    for domain, pack_type in pack_types.items():
        if pack_type is not known.get(domain, known["custom"]):
            raise FingerprintError(
                f"Cannot identify the implementation of domain {domain!r}",
                hint=(
                    "only the built-in geo, org and generic packs can be identified. "
                    "To use your own data or rules, load records with "
                    "Resolver.from_records() and add a capability with a version"
                ),
            )
    return {domain: pack_type.__qualname__ for domain, pack_type in pack_types.items()}


def verify_registered_pack_types(domains: Sequence[str]) -> None:
    """Resolve only built-ins before a verified peer executes pack factories."""
    from resolvekit.core.registry import _ensure_builtin_factories, get_pack_factory

    _ensure_builtin_factories()
    # An unregistered domain opens with the generic pack, which needs no check.
    verify_pack_types(
        {
            domain: factory
            for domain in domains
            if (factory := get_pack_factory(domain)) is not None
        }
    )


_CUSTOM_RESOLVER_HINT = (
    "a subclass may add methods but not replace those of Resolver. Put your code in "
    "a class that holds a resolver, or in a capability with a version"
)


def _verify_resolver_type(resolver: Resolver) -> None:
    from resolvekit.core.api.resolver import Resolver

    resolver_type = type(resolver)
    missing = object()
    for name in ("__delattr__", "__getattr__", "__getattribute__", "__setattr__"):
        if getattr_static(resolver_type, name, missing) is not getattr_static(
            Resolver, name, missing
        ):
            raise FingerprintError(
                f"Cannot identify custom resolver behavior in {name}",
                hint=_CUSTOM_RESOLVER_HINT,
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
                f"Cannot identify custom resolver behavior in {name}",
                hint=_CUSTOM_RESOLVER_HINT,
            )


def _policy_identity(resolver: Resolver) -> dict[str, Any]:
    normalizer = resolver._normalizer
    if type(normalizer) is not TextNormalizer:
        raise FingerprintError(
            "Cannot identify a custom text normalizer",
            hint="change the text before you pass it to the resolver",
        )
    sentinels = resolver._sentinel_blocklist
    if sentinels is not None and type(sentinels) is not SentinelBlocklist:
        raise FingerprintError(
            "Cannot identify a custom sentinel policy",
            hint="use SentinelBlocklist(extra=...) or SentinelBlocklist(replace=...)",
        )
    options = resolver._open_options()
    if not isinstance(options.trace, bool):
        raise FingerprintError(
            "Cannot identify a caller-supplied trace sink",
            hint="open the resolver with trace=True or trace=False",
        )
    return {
        "max_query_length": options.max_query_length,
        "default_timeout": _number(options.default_timeout),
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


def _capability_identity(compiled: CompiledCapabilities) -> list[dict[str, object]]:
    """Describe the custom capabilities, whose code only a version identifies.

    The order of the selection counts, because it orders equal candidates. The
    batch size is left out, because it changes no answer.
    """
    if unversioned := [b.label for b in compiled.custom if not b.capability.version]:
        names = ", ".join(map(repr, unversioned))
        raise FingerprintError(
            f"Cannot identify the code of a capability without a version: {names}. "
            "Set version in its class"
        )
    try:
        check_class_names(bound.capability for bound in compiled.custom)
        settings = [settings_of(bound.capability) for bound in compiled.custom]
    except ValueError as error:
        raise FingerprintError(f"Cannot identify the resolver: {error}") from error
    return [
        {
            "name": bound.label,
            "version": bound.capability.version,
            "hint_keys": sorted(bound.capability.hint_keys),
            "overrides_stored": bound.capability.overrides_stored,
            "candidate_limit": bound.capability.candidate_limit,
            "domains": sorted(bound.domains),
            "settings": {k: v for k, v in values.items() if k != "batch_size"},
        }
        for bound, values in zip(compiled.custom, settings, strict=True)
    ]


def fingerprint(resolver: Resolver) -> str:
    """Verify live data generations, then identify the resulting resolver."""
    if resolver._closed:
        raise ResolverClosedError("Cannot identify a closed resolver")
    selection = resolver._selection
    compiled = resolver._compiled
    if not selection.bases or compiled is None:
        raise FingerprintError(
            "Cannot identify a resolver opened from an injected runner"
        )
    capabilities = _capability_identity(compiled)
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
            "shipped": [pack.is_shipped for pack in selection.packs],
            "artifacts": artifacts,
            "plan": compiled.identity,
            # Present only when used, as for the preferences in the plan.
            **({"capabilities": capabilities} if capabilities else {}),
            "decisions": {
                domain: (_number(profile.threshold), profile.score_basis)
                for domain, profile in resolver.profile.domains.items()
            },
            "policies": _policy_identity(resolver),
            "stores": _store_identity(resolver),
            "packs": verify_pack_types(resolver._pack_types),
            "implementation": implementation_identity(resolver._pack_types).model_dump(
                mode="json"
            ),
        }
        return "sha256:" + hashlib.sha256(canonical_json(value)).hexdigest()
    except (OSError, ValueError, TypeError) as exc:
        raise FingerprintError(f"Cannot verify the effective catalogue: {exc}") from exc
