"""Prepare standalone and overlay BYOD packs for the resolver."""

from __future__ import annotations

import shutil
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from resolvekit._core.errors_base import (
    ResolvekitWarning,
)
from resolvekit._core.registry import record_rules_for
from resolvekit.specs import Column, EntityType

if TYPE_CHECKING:
    from resolvekit._core.byod.build import ByodBuildOutcome
    from resolvekit._core.byod.intake import RecordSchema
    from resolvekit._core.datapack import LoadedDataPack
    from resolvekit._core.store.interface import EntityStore

_PACKAGE = str(Path(__file__).parents[2])


def warn_user(message: str) -> None:
    """Warn at the first caller outside the package."""
    warnings.warn(message, ResolvekitWarning, skip_file_prefixes=(_PACKAGE,))


@contextmanager
def cleanup_failed_open(outcome: ByodBuildOutcome) -> Iterator[None]:
    """Discard a private build if opening fails. Cached packs may be shared."""
    try:
        yield
    except BaseException:
        if outcome.private:
            shutil.rmtree(outcome.pack_dir, ignore_errors=True)
        raise


@dataclass(frozen=True)
class AugmentPrep:
    """Verified build outcome and the ordered catalogue selected for it."""

    outcome: ByodBuildOutcome
    base_packs: tuple[LoadedDataPack, ...]
    prior_overlays: tuple[LoadedDataPack, ...]

    @property
    def output(self) -> LoadedDataPack:
        if self.outcome.verified_pack is None:
            raise ValueError("Augmentation requires a verified output pack")
        return self.outcome.verified_pack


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
    entity_type: str | Column | EntityType | None,
    valid_from: str | None,
    valid_until: str | None,
    cache: bool,
) -> ByodBuildOutcome:
    """Build a standalone (base) BYOD pack from user-supplied records.

    Owns the namespace guard, ``read_records``, the code systems
    that a domain infers, ``RecordSchema.resolve``, and ``build_byod_pack`` for
    ``pack_type="base"``.

    Args:
        data: Records in any supported form.
        domain: Domain name. A domain without a pack uses the generic rules.
        namespace: Entity-ID prefix; when ``None``, *domain* is used.
        name: Canonical name column name(s).
        id: Column whose values become entity-ID seeds. With ``None``, the keys
            of a ``dict`` are the seeds, and other records are numbered in order.
        aliases: Alias column name(s).
        codes: Code columns (list or dict form).
        attrs: Attribute columns or ``"rest"`` to keep all unlisted.
        entity_type: Column name or literal to stamp on all entities.
        valid_from: Column of the first day on which a record holds.
        valid_until: Column of the first day on which it no longer holds.
        cache: Cache the built pack on disk.

    Returns:
        ``ByodBuildOutcome`` with the finished pack directory and tally counters.

    Raises:
        RecordsError: If a record has no name, a repeated ID or a value that
            cannot be stored.
        ValueError: If *domain* or *namespace* contains disallowed characters, or
            *entity_type* is blank.
    """
    from resolvekit._core.byod.build import build_byod_pack
    from resolvekit._core.byod.intake import (
        RecordSchema,
        missing_declared_ids,
        named_columns,
        read_records,
        validate_namespace,
    )

    # Check both names before any filesystem work.
    try:
        validate_namespace(domain)
    except ValueError:
        raise ValueError(
            f"Invalid domain {domain!r}: must match "
            r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$ (no slashes, dots, or leading dashes)"
        ) from None
    effective_namespace = domain if namespace is None else validate_namespace(namespace)

    if isinstance(entity_type, str) and not entity_type.strip():
        raise ValueError(
            "entity_type must not be blank. Leave it out to use the domain as the type"
        )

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

    type_column = entity_type.name if isinstance(entity_type, Column) else None
    listed_attrs = None if attrs == "rest" else attrs
    records = read_records(
        data,
        columns=named_columns(
            name,
            id,
            aliases,
            codes,
            listed_attrs,
            type_column,
            valid_from,
            valid_until,
        ),
    )
    missing_ids = missing_declared_ids(records, id) if id is not None else []
    if missing_ids:
        first = missing_ids[0]
        warnings.warn(
            f"record {first.row}: {first.message} ({len(missing_ids)} of "
            f"{len(records)} records have no ID). Resolver.from_records will require a valid "
            "ID in every row when id= is specified in a future release.",
            ResolvekitWarning,
            skip_file_prefixes=(_PACKAGE,),
        )
    if aliases:
        alias_columns = [aliases] if isinstance(aliases, str) else aliases
        unseen_aliases = set(alias_columns)
        for row in records:
            unseen_aliases.difference_update(row)
            if not unseen_aliases:
                break
        missing_aliases = [
            column for column in alias_columns if column in unseen_aliases
        ]
        if records and missing_aliases:
            warnings.warn(
                f"Alias columns {missing_aliases!r} are missing from the record "
                "schema. Resolver.from_records will require declared alias "
                "columns in a future release.",
                ResolvekitWarning,
                skip_file_prefixes=(_PACKAGE,),
            )

    entity_type_is_literal = None
    if isinstance(entity_type, EntityType):
        entity_type_is_literal = True
        entity_type = entity_type.value
    elif isinstance(entity_type, Column):
        entity_type_is_literal = False
        entity_type = entity_type.name
        if records and not any(entity_type in row for row in records):
            raise ValueError(f"Entity type column {entity_type!r} is missing")

    schema = RecordSchema.resolve(
        records,
        name=name,
        id=id,
        aliases=aliases,
        codes=codes,
        attrs=attrs,
        entity_type=entity_type,
        entity_type_is_literal=entity_type_is_literal,
        known_systems=record_rules_for(domain).code_columns,
        valid_from=valid_from,
        valid_until=valid_until,
    )

    return build_byod_pack(
        records=records,
        schema=schema,
        domain=domain,
        namespace=effective_namespace,
        pack_type="base",
        link_on=[],
        on_miss="mint",
        cache=cache,
        byod_missing_declared_id=bool(missing_ids),
    )


def _augment_name_fallback(
    link_on: list[str],
    add_aliases: str | list[str] | None,
    add_codes: list[str] | dict[str, str] | None,
) -> list[str]:
    """Return the columns that name a row when its ``name`` column is empty.

    The alias columns come first, in order, and the first non-empty one names
    the row. Without aliases, the first linked code system names it, then the
    first added code column. An alias column holding several values names the
    row with its first non-empty value.
    """
    if add_aliases:
        return [add_aliases] if isinstance(add_aliases, str) else list(add_aliases)
    linked_codes = [system for system in link_on if system != "name"]
    if linked_codes:
        return linked_codes[:1]
    if isinstance(add_codes, dict):
        return list(add_codes.values())[:1]
    return list(add_codes or ())[:1]


def _warn_weak_links(
    *,
    table: str,
    records: list[dict[str, Any]],
    schema: RecordSchema,
    link_on: list[str],
    outcome: ByodBuildOutcome,
) -> None:
    """Warn when a table lacks a link column or none of its rows was used."""
    if not records:
        return
    available = set().union(*records)
    # A sole alias can stand in for an absent name, so alias columns count too.
    columns = {
        "name": {schema.names[0], "name", *schema.aliases},
        **{system: {column} for system, column in (schema.lookup_codes or {}).items()},
    }
    missing = [name for name in link_on if columns[name].isdisjoint(available)]
    if (outcome.linked or outcome.minted) and not missing:
        return
    message = (
        f"{table}: {outcome.linked} of {len(records)} rows linked (new entities: "
        f"{outcome.minted}, skipped: {outcome.skipped}, ambiguous: {outcome.ambiguous})"
    )
    if missing:
        message += f"; the table has no column for link_on {missing!r}"
    warn_user(message)


def prepare_augment_pack(
    *,
    data: Any,
    link_on: list[str],
    columns: dict[str, str] | None,
    add_codes: list[str] | dict[str, str] | None,
    add_aliases: str | list[str] | None,
    add_attrs: list[str] | Literal["rest"] | None,
    valid_from: str | None,
    valid_until: str | None,
    on_miss: Literal["mint", "skip", "error"],
    namespace: str | None,
    cache: bool,
    loaded_modules: dict[str, list[LoadedDataPack]],
    loaded_overlays: list[LoadedDataPack],
    store_for_domain: Callable[[str], EntityStore],
    parents_verified: bool = False,
    table: str = "augment()",
) -> AugmentPrep:
    """Build a verified overlay against the resolver's visible catalogue.

    ``table`` names the input in warnings.
    """
    from resolvekit._core.byod.build import build_byod_pack
    from resolvekit._core.byod.intake import (
        RecordSchema,
        named_columns,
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
            "a single-domain base. Open one with the data of one domain"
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

    base_packs = tuple(loaded_modules[domain])
    parents = tuple(pack for pack in loaded_overlays if pack.pack_id == domain)
    listed_attrs = None if add_attrs == "rest" else add_attrs
    records = read_records(
        data,
        columns=named_columns(
            columns,
            "name",
            link_on,
            add_aliases,
            add_codes,
            listed_attrs,
            valid_from,
            valid_until,
        ),
    )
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
        creates=on_miss == "mint",
        valid_from=valid_from,
        valid_until=valid_until,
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
        parents_verified=parents_verified,
    )
    with cleanup_failed_open(outcome):
        _warn_weak_links(
            table=table,
            records=records,
            schema=schema,
            link_on=link_on,
            outcome=outcome,
        )
        if outcome.unused_dates:
            warn_user(
                f"{table}: {outcome.unused_dates} of {len(records)} rows have dates "
                "and link to a loaded entity, which keeps its own dates. valid_from "
                "and valid_until apply to new entities only"
            )
    return AugmentPrep(
        outcome=outcome,
        base_packs=base_packs,
        prior_overlays=parents,
    )
