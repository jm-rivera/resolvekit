"""Prepare standalone and overlay BYOD packs for the resolver."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from resolvekit.core.byod.build import ByodBuildOutcome
    from resolvekit.core.datapack import LoadedDataPack
    from resolvekit.core.store.interface import EntityStore


@contextmanager
def cleanup_failed_open(pack_dir: Path, *, cache: bool) -> Iterator[None]:
    """Discard a private build if opening fails. Cached packs may be shared."""
    try:
        yield
    except BaseException:
        if not cache:
            shutil.rmtree(pack_dir, ignore_errors=True)
        raise


# ---------------------------------------------------------------------------
# AugmentPrep: thin carrier returned by prepare_augment_pack
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AugmentPrep:
    """Outcome of ``prepare_augment_pack``.

    Attributes:
        outcome: Build outcome (pack_dir, tally counters).
        base_dirs: Ordered base datapack directories for the composed resolver.
        prior_overlay_dirs: Ordered prior-overlay datapack directories, oldest
            first.  Empty for a first-generation augment.  Carried forward so
            ``augment()`` can compose ``[*base_dirs, *prior_overlay_dirs, new_overlay]``
            and preserve all earlier overlays.
        domain: The single base domain resolved from the resolver's loaded modules.
    """

    outcome: ByodBuildOutcome
    base_dirs: list[Path]
    prior_overlay_dirs: list[Path]
    domain: str


# ---------------------------------------------------------------------------
# prepare_standalone_pack
# ---------------------------------------------------------------------------


def prepare_standalone_pack(
    *,
    data: Any,
    domain: str,
    namespace: str | None,
    name: str | list[str],
    id: str | None,
    aliases: str | list[str] | None,
    codes: list[str] | dict[str, str] | None,
    attrs: list[str] | Literal["rest"] | None,
    entity_type: str | None,
    cache: bool,
) -> ByodBuildOutcome:
    """Build a standalone (base) BYOD pack from user-supplied records.

    Owns the namespace guard, ``read_records``, domain ``KNOWN_CODE_SYSTEMS``
    lookup, ``RecordSchema.resolve``, and ``build_byod_pack`` for
    ``pack_type="base"``.

    Args:
        data: Records in any supported form.
        domain: Domain pack (``"custom"``, ``"geo"``, or ``"org"``).
        namespace: Entity-ID prefix; when ``None``, *domain* is used after
            validation.
        name: Canonical name column name(s).
        id: Column whose values become entity-ID seeds; ``None`` → sequential.
        aliases: Alias column name(s).
        codes: Code columns (list or dict form).
        attrs: Attribute columns or ``"rest"`` to keep all unlisted.
        entity_type: Column name or literal to stamp on all entities.
        cache: Cache the built pack on disk.

    Returns:
        ``ByodBuildOutcome`` with the finished pack directory and tally counters.

    Raises:
        ValueError: If *namespace* (or *domain* when *namespace* is None)
            contains disallowed characters.
    """
    from resolvekit.core.byod.build import build_byod_pack
    from resolvekit.core.byod.intake import (
        RecordSchema,
        read_records,
        validate_namespace,
    )

    # Namespace guard is the first act, before any filesystem work.
    # M1: when namespace is not given, validate the domain string and name
    # the parameter that should carry a valid value in the error message.
    if namespace is not None:
        effective_namespace = validate_namespace(namespace)
    else:
        try:
            effective_namespace = validate_namespace(domain)
        except ValueError:
            raise ValueError(
                f"Invalid domain {domain!r}: must match "
                r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$ (no slashes, dots, or leading dashes). "
                "Pass an explicit namespace= if you want a different entity-ID prefix."
            ) from None

    # Row adapters may run user code before schema inference.
    if isinstance(name, list):
        name = list(name)
    if isinstance(aliases, list):
        aliases = list(aliases)
    if isinstance(codes, dict):
        codes = dict(codes.items())
    elif isinstance(codes, list):
        codes = list(codes)
    if isinstance(attrs, list):
        attrs = list(attrs)

    records = read_records(data)

    # Inference hints for known code systems come from the domain's linker.
    known_systems: frozenset[str] = frozenset()
    if domain == "geo":
        from resolvekit.packs.geo.linker import GeoLinker

        known_systems = GeoLinker.KNOWN_CODE_SYSTEMS
    elif domain == "org":
        from resolvekit.packs.org.linker import OrgLinker

        known_systems = OrgLinker.KNOWN_CODE_SYSTEMS

    schema = RecordSchema.resolve(
        records,
        name=name,
        id=id,
        aliases=aliases,
        codes=codes,
        attrs=attrs,
        entity_type=entity_type,
        known_systems=known_systems,
    )

    return build_byod_pack(
        records=records,
        schema=schema,
        domain=domain,
        namespace=effective_namespace,
        pack_type="base",
        base_paths=None,
        link_on=[],
        on_miss="mint",
        cache=cache,
    )


# ---------------------------------------------------------------------------
# prepare_augment_pack
# ---------------------------------------------------------------------------


def _augment_name_fallback(
    link_on: list[str],
    add_aliases: str | list[str] | None,
    add_codes: list[str] | dict[str, str] | None,
) -> list[str]:
    """Return the column that names a row when its ``name`` column is empty.

    The first alias column comes first, then the first linked code system,
    then the first added code column. An alias column holding several values
    names the row with its first non-empty value.
    """
    if add_aliases:
        return [add_aliases if isinstance(add_aliases, str) else add_aliases[0]]
    linked_codes = [system for system in link_on if system != "name"]
    if linked_codes:
        return linked_codes[:1]
    if isinstance(add_codes, dict):
        return list(add_codes.values())[:1]
    return list(add_codes or ())[:1]


def prepare_augment_pack(
    *,
    data: Any,
    link_on: list[str],
    columns: dict[str, str] | None,
    add_codes: list[str] | dict[str, str] | None,
    add_aliases: str | list[str] | None,
    add_attrs: list[str] | Literal["rest"] | None,
    on_miss: Literal["mint", "skip", "error"],
    namespace: str | None,
    cache: bool,
    loaded_modules: dict[str, list[LoadedDataPack]],
    loaded_overlays: list[LoadedDataPack],
    store_for_domain: Callable[[str], EntityStore],
) -> AugmentPrep:
    """Build a verified overlay against the resolver's visible catalogue."""
    from resolvekit.core.byod.build import build_byod_pack
    from resolvekit.core.byod.intake import (
        RecordSchema,
        read_records,
        validate_namespace,
    )

    # Validate namespace before any filesystem work.
    if namespace is not None:
        validate_namespace(namespace)
    if on_miss not in {"mint", "skip", "error"}:
        raise ValueError(f"Unknown on_miss policy {on_miss!r}")

    # Reject empty link_on: each overlaid row must link via some system.
    if not link_on:
        raise ValueError(
            "link_on cannot be empty; use Resolver.from_records to stand up "
            "a standalone pack"
        )

    # Resolve the single base domain.
    loaded_domains = list(loaded_modules.keys())
    if len(loaded_domains) == 0:
        raise ValueError("resolver has no loaded domain modules")
    if len(loaded_domains) > 1:
        raise ValueError(
            f"resolver has multiple domains {loaded_domains!r}; augment requires "
            "a single-domain base — pass a domain-filtered resolver"
        )
    domain = loaded_domains[0]

    # Capture options before consulting the backend or reading rows.
    link_on = list(link_on)
    if isinstance(add_codes, dict):
        add_codes = dict(add_codes.items())
    elif isinstance(add_codes, list):
        add_codes = list(add_codes)
    if isinstance(add_aliases, list):
        add_aliases = list(add_aliases)
    if isinstance(add_attrs, list):
        add_attrs = list(add_attrs)

    # A custom mapping may compute lookups from a mutable backing index.
    # Capture only the roles the schema consumes, including the distinction
    # between a declared link column and a default supplied by get().
    explicit_links = None
    id_column = "id" if columns and "id" in columns else None
    if columns:
        aliases = [add_aliases] if isinstance(add_aliases, str) else add_aliases or []
        roles = dict.fromkeys(["name", *aliases, *link_on, *(add_codes or ())])
        if id_column:
            roles[id_column] = None
        explicit_links = frozenset(key for key in link_on if key in columns)
        columns = {
            key: value for key in roles if (value := columns.get(key)) is not None
        }
    elif columns is not None:
        columns = {}

    store = store_for_domain(domain)
    available_systems = store.code_systems()
    # Validate every link_on entry against the live code systems.
    invalid = [s for s in link_on if s != "name" and s not in available_systems]
    if invalid:
        raise ValueError(
            f"link_on contains unknown system(s) {invalid!r}. "
            f"Available: {sorted(available_systems)}"
        )

    base_packs = loaded_modules[domain]
    parents = [pack for pack in loaded_overlays if pack.pack_id == domain]
    records = read_records(data)
    schema = RecordSchema.resolve(
        records,
        name=["name", *_augment_name_fallback(link_on, add_aliases, add_codes)],
        id=id_column,
        explicit_links=explicit_links,
        codes=add_codes or [],
        aliases=add_aliases,
        attrs=add_attrs,
        columns=columns,
        link_on=link_on,
    )
    outcome = build_byod_pack(
        records=records,
        schema=schema,
        domain=domain,
        namespace=namespace or domain,
        pack_type="overlay",
        link_on=link_on,
        on_miss=on_miss,
        cache=cache,
        base_packs=base_packs,
        parents=parents,
        borrowed_store=store,
    )
    return AugmentPrep(
        outcome=outcome,
        base_dirs=[pack.base_path for pack in base_packs],
        prior_overlay_dirs=[pack.base_path for pack in parents],
        domain=domain,
    )
