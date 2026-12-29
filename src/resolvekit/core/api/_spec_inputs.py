"""Bind the tables of a recipe and open all of its sources in one resolver."""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import dataclass
from inspect import getattr_static
from pathlib import Path
from typing import TYPE_CHECKING, Any

from resolvekit.core.byod.intake import (
    is_missing_record_value,
    missing_declared_ids,
    read_records,
)
from resolvekit.core.byod.prepare import warn_user
from resolvekit.core.errors import RecordsError
from resolvekit.core.registry import record_rules_for
from resolvekit.specs import Column, Datapacks, Modules, Overlay, RecordSource

if TYPE_CHECKING:
    from resolvekit.core.api.loading.store_builder import _DomainStores
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.api.resolver_spec import ResolverSpec
    from resolvekit.core.byod.build import ByodBuildOutcome
    from resolvekit.core.catalogue.options import OpenOptions
    from resolvekit.core.datapack import LoadedDataPack


def _declarations(spec: ResolverSpec) -> tuple[RecordSource | Overlay, ...]:
    return (*spec._tables(), *spec.overlays)


def validate_input_bindings(
    spec: ResolverSpec, inputs: Mapping[str, object] | None
) -> dict[str, object]:
    """Capture and validate all binding names before reading any table."""
    bound: dict[str, object] = {}
    if inputs is not None:
        if not isinstance(inputs, Mapping):
            raise ValueError("inputs must be a mapping of names to record tables")
        for key, value in inputs.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError(f"Invalid record input binding name {key!r}")
            if key in bound:
                raise ValueError(f"Duplicate record input binding {key!r}")
            bound[key] = value

    requested = {declaration.input for declaration in _declarations(spec)}
    missing = sorted(requested - bound.keys())
    extra = sorted(bound.keys() - requested)
    if missing or extra:
        raise ValueError(
            f"Invalid record input bindings (missing {missing!r}, extra {extra!r})"
        )
    return bound


def _columns(value: str | tuple[str, ...] | None) -> tuple[str, ...]:
    if value is None:
        return ()
    return (value,) if isinstance(value, str) else value


def _code_columns(codes: tuple[str, ...] | dict[str, str] | None) -> tuple[str, ...]:
    """Return the columns of a code list or a ``{system: column}`` mapping."""
    return tuple(codes.values() if isinstance(codes, dict) else codes or ())


def _required_columns(declaration: RecordSource | Overlay) -> tuple[str, ...]:
    if isinstance(declaration, RecordSource):
        return (
            *_columns(declaration.name),
            *_columns(declaration.id),
            *_columns(declaration.aliases),
            *_code_columns(declaration.codes),
            *_columns(declaration.attrs if declaration.attrs != "rest" else None),
            *_columns(
                declaration.entity_type.name
                if isinstance(declaration.entity_type, Column)
                else None
            ),
        )
    # As in augment(), ``columns`` renames roles and listed codes. A code mapping
    # and add_attrs already name their columns.
    renames = declaration.columns or {}
    add_codes = declaration.add_codes
    renamed = (*declaration.link_on, *_columns(declaration.add_aliases))
    if not isinstance(add_codes, dict):
        renamed += _code_columns(add_codes)
    return (
        *(renames.get(role, role) for role in renamed),
        *(renames[role] for role in ("name", "id") if role in renames),
        *(_code_columns(add_codes) if isinstance(add_codes, dict) else ()),
        *_columns(declaration.add_attrs if declaration.add_attrs != "rest" else None),
    )


def _check_columns(
    binding: str,
    available: set[str],
    required: tuple[str, ...],
) -> None:
    for column in required:
        if column not in available:
            raise ValueError(f"Input {binding!r} is missing column {column!r}")


def _freeze_records(
    declaration: RecordSource | Overlay, data: object
) -> list[dict[str, Any]]:
    binding = declaration.input
    required = _required_columns(declaration)
    data_type = type(data)
    if data_type.__name__ == "LazyFrame" and data_type.__module__.startswith("polars."):
        raise ValueError(
            f"Input {binding!r} is a lazy Polars frame; call collect() before binding"
        )

    # Eager dataframe schemas can be checked before accessing their rows.
    frame_columns = getattr(data, "columns", None)
    if frame_columns is not None:
        columns = list(frame_columns)
        if any(not isinstance(col, str) or not col.strip() for col in columns):
            raise ValueError(f"Input {binding!r} has an invalid dataframe column name")
        if len(set(columns)) != len(columns):
            raise ValueError(f"Input {binding!r} has duplicate dataframe columns")
        _check_columns(binding, set(columns), required)
    if isinstance(data, dict):
        for key, row in data.items():
            if not isinstance(row, Mapping):
                raise ValueError(
                    f"Input {binding!r} has an invalid record at key {key!r}"
                )

    try:
        rows = read_records(data, strict_columns=True)
    except RecordsError as exc:
        raise RecordsError(exc.problems, table=binding) from None
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(f"Cannot read record input {binding!r}: {exc}") from exc

    available: set[str] = set()
    frozen: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise ValueError(
                f"Input {binding!r} record {index} must be a record mapping"
            )
        if any(not isinstance(col, str) or not col.strip() for col in row):
            raise ValueError(
                f"Input {binding!r} record {index} has an invalid column name"
            )
        available.update(row)
        try:
            frozen.append(deepcopy(dict(row)))
        except Exception as exc:
            raise ValueError(
                f"Cannot copy record input {binding!r} record {index}: {exc}"
            ) from exc

    if (
        isinstance(declaration, RecordSource)
        and declaration.id is not None
        and (problems := missing_declared_ids(frozen, declaration.id))
    ):
        raise RecordsError(problems, table=binding)
    if frame_columns is not None and not frozen:
        available.update(columns)
    # Plain rows carry the only schema, so an empty table has none to check.
    if frozen or frame_columns is not None:
        _check_columns(binding, available, required)
    return frozen


def _freeze_all(
    declarations: Sequence[RecordSource | Overlay], bindings: Mapping[str, object]
) -> dict[str, list[dict[str, Any]]]:
    """Take a private copy of each table before the first build from them."""
    return {
        declaration.input: _freeze_records(declaration, bindings[declaration.input])
        for declaration in declarations
    }


def _warn_unstable_ids(source: RecordSource, rows: list[dict[str, Any]]) -> None:
    """Warn when row order decides entity IDs. Keyed records carry their own."""
    if source.id is None and any(
        is_missing_record_value(row.get("__id__")) for row in rows
    ):
        warn_user(
            f"Input {source.input!r} has no id= column, so entity IDs follow the row "
            "order. Saved IDs can point to other entities when the table changes"
        )


@dataclass(frozen=True, slots=True)
class RecordTable:
    """A table to build into a datapack, with the options of ``from_records()``.

    ``input`` is its name in a recipe.
    """

    data: Any
    options: Mapping[str, Any]
    input: str | None = None


@contextmanager
def _named_in_errors(table: str | None) -> Iterator[None]:
    """Add the name of the recipe input to the problems found in its records."""
    try:
        yield
    except RecordsError as exc:
        if table is None:
            raise
        raise RecordsError(exc.problems, table=table) from None


def open_sources(
    cls: type[Resolver],
    parts: Sequence[str | Path | RecordTable],
    load_options: Mapping[str, Any],
    *,
    warm: bool,
    overlays: Sequence[Overlay] = (),
    read_overlays: Callable[[], Mapping[str, list[dict[str, Any]]]] = dict,
) -> tuple[Resolver, dict[str, ByodBuildOutcome]]:
    """Open datapack directories and tables together, in the order given.

    ``read_overlays`` gives the rows of each overlay, by input name.

    Returns the resolver and the build outcome of each overlay, by input name. The
    resolver owns the private builds, and a failed open deletes them.
    """
    from resolvekit.core.api.loading.paths import _build_resolver_from_paths
    from resolvekit.core.byod.prepare import (
        prepare_augment_pack,
        prepare_standalone_pack,
    )
    from resolvekit.core.catalogue.opening import finish_open
    from resolvekit.core.catalogue.selection import SharedDirectory

    outcomes: dict[str, ByodBuildOutcome] = {}
    with ExitStack() as pending:
        directories: list[SharedDirectory] = []

        def retain(outcome: ByodBuildOutcome) -> Path:
            if outcome.private:
                directory = SharedDirectory(outcome.pack_dir)
                pending.callback(directory.acquire())
                directories.append(directory)
            return outcome.pack_dir

        def prepare_overlays(
            domains: dict[str, _DomainStores], loaded: dict[str, LoadedDataPack]
        ) -> None:
            if len(domains) != 1:
                raise ValueError(
                    f"Overlays need sources of one domain, got {tuple(domains)!r}. "
                    "List only the modules, datapacks and tables of that domain"
                )
            domain, stores = next(iter(domains.items()))
            tables = read_overlays()
            normalizer = record_rules_for(domain).normalizer
            for layer in overlays:
                with _named_in_errors(layer.input):
                    prep = prepare_augment_pack(
                        data=tables[layer.input],
                        loaded_modules={domain: list(stores.bases)},
                        loaded_overlays=list(loaded.values()),
                        store_for_domain=lambda _: stores.merged(normalizer),
                        parents_verified=True,
                        table=f"Input {layer.input!r}",
                        **layer._loader_options(),
                    )
                retain(prep.outcome)
                outcomes[layer.input] = prep.outcome
                pack = prep.output
                stores.append_overlay(pack, load_options["sqlite_tuning"])
                loaded[pack.module_id] = pack

        def build(table: RecordTable) -> Path:
            with _named_in_errors(table.input):
                outcome = prepare_standalone_pack(data=table.data, **table.options)
            return retain(outcome)

        paths = [
            build(part) if isinstance(part, RecordTable) else part for part in parts
        ]
        cold: dict[str, Any] = {**load_options, "warm": False}
        # Capabilities bind to the catalogue with every overlay in it, so the
        # overlays are built inside the open.
        resolver = (
            _build_resolver_from_paths(
                cls=cls,
                datapack_paths=paths,
                prepare_overlays=prepare_overlays,
                **cold,
            )
            if overlays
            else cls.from_datapacks(datapack_paths=paths, **cold)
        )
        return finish_open(resolver, directories, warm=warm), outcomes


def _overridden_loader(cls: type[Resolver]) -> str | None:
    """Name a public method that an overlay build would bypass on ``cls``."""
    from resolvekit.core.api.resolver import Resolver

    return next(
        (
            name
            for name in ("from_datapacks", "augment", "store_for_domain")
            if getattr_static(cls, name) is not getattr_static(Resolver, name)
        ),
        None,
    )


def open_recipe(
    cls: type[Resolver],
    spec: ResolverSpec,
    inputs: Mapping[str, object] | None,
    options: OpenOptions,
) -> tuple[Resolver, dict[str, ByodBuildOutcome]]:
    """Open every source and overlay of a recipe in one resolver.

    Returns the resolver and the build outcome of each overlay, by input name.
    """
    from resolvekit.core.api.loading.module_catalog import _selected_module_paths

    if spec.overlays and (method := _overridden_loader(cls)):
        raise ValueError(
            f"A recipe with overlays cannot call the {method}() override on "
            f"{cls.__name__}. Open the base and add each layer with augment(), "
            "for example from_records().augment()."
        )
    bindings = validate_input_bindings(spec, inputs)
    selections = [s.ids for s in spec.sources if isinstance(s, Modules)]
    parts: list[str | Path | RecordTable] = [*_selected_module_paths(selections)]
    tables = _freeze_all(spec._tables(), bindings)
    read_overlays = functools.cache(
        functools.partial(_freeze_all, spec.overlays, bindings)
    )
    if tables:
        read_overlays()  # Report a bad overlay before building a table.
    for source in spec.sources:
        if isinstance(source, Datapacks):
            parts.extend(source.paths)
        elif isinstance(source, RecordSource):
            rows = tables[source.input]
            _warn_unstable_ids(source, rows)
            parts.append(RecordTable(rows, source._loader_options(), source.input))
    return open_sources(
        cls,
        parts,
        options.factory_kwargs(),
        warm=options.warm,
        overlays=spec.overlays,
        read_overlays=read_overlays,
    )
