"""Bind and validate named sources for a declarative resolver build."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import replace
from inspect import getattr_static
from typing import TYPE_CHECKING, Any

from resolvekit.core.byod.intake import (
    is_missing_record_value,
    missing_declared_id,
    read_records,
)
from resolvekit.specs import Column, Overlay, RecordSource

if TYPE_CHECKING:
    from pathlib import Path

    from resolvekit.core.api.loading.store_builder import _DomainStores
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.api.resolver_spec import ResolverSpec
    from resolvekit.core.catalogue.options import OpenOptions, ResolverLoadOptions
    from resolvekit.core.datapack import LoadedDataPack


def _declarations(spec: ResolverSpec) -> tuple[RecordSource | Overlay, ...]:
    return (spec.records, *spec.overlays) if spec.records is not None else spec.overlays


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
    if spec.records is not None:
        from resolvekit.core.registry import _ensure_builtin_factories, get_pack_factory

        _ensure_builtin_factories()
        if get_pack_factory(spec.records.domain) is None:
            raise ValueError(f"No registered pack for domain {spec.records.domain!r}")
    return bound


def _columns(value: str | tuple[str, ...] | None) -> tuple[str, ...]:
    if value is None:
        return ()
    return (value,) if isinstance(value, str) else value


def _required_columns(declaration: RecordSource | Overlay) -> tuple[str, ...]:
    if isinstance(declaration, RecordSource):
        return (
            *_columns(declaration.name),
            *_columns(declaration.id),
            *_columns(declaration.aliases),
            *(declaration.codes or ()),
            *_columns(declaration.attrs if declaration.attrs != "rest" else None),
            *_columns(
                declaration.entity_type.name
                if isinstance(declaration.entity_type, Column)
                else None
            ),
        )
    return (
        *declaration.link_on,
        *_columns(declaration.add_aliases),
        *(declaration.add_codes or ()),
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
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(f"Cannot read record input {binding!r}: {exc}") from exc

    available: set[str] = set()
    frozen: list[dict[str, Any]] = []
    for row_number, row in enumerate(rows, start=1):
        if not isinstance(row, Mapping):
            raise ValueError(
                f"Input {binding!r} row {row_number} must be a record mapping"
            )
        if any(not isinstance(col, str) or not col.strip() for col in row):
            raise ValueError(
                f"Input {binding!r} row {row_number} has an invalid column name"
            )
        available.update(row)
        try:
            frozen.append(deepcopy(dict(row)))
        except Exception as exc:
            raise ValueError(
                f"Cannot copy record input {binding!r} row {row_number}: {exc}"
            ) from exc

    if (
        isinstance(declaration, RecordSource)
        and declaration.id is not None
        and (problem := missing_declared_id(frozen, declaration.id))
    ):
        raise ValueError(f"Input {binding!r}: {problem}")
    if frame_columns is not None and not frozen:
        available.update(columns)
    # Plain rows carry the only schema, so an empty table has none to check.
    if frozen or frame_columns is not None:
        _check_columns(binding, available, required)

    if isinstance(declaration, RecordSource):
        names = _columns(declaration.name)
        for row_number, row in enumerate(frozen, start=1):
            if all(is_missing_record_value(row.get(col)) for col in names):
                raise ValueError(
                    f"Input {binding!r} row {row_number} has no name in columns {names!r}"
                )
    return frozen


def freeze_record_inputs(
    spec: ResolverSpec, bindings: Mapping[str, object]
) -> dict[str, list[dict[str, Any]]]:
    """Take a private copy of each table before the first BYOD build."""
    return {
        declaration.input: _freeze_records(declaration, bindings[declaration.input])
        for declaration in _declarations(spec)
    }


def _source_paths(cls: type[Resolver], spec: ResolverSpec) -> list[str | Path]:
    """Resolve the existing base without opening a matching runtime."""
    from resolvekit.core.api.loading.module_catalog import (
        _auto_domain_paths,
        _resolve_requested_module_paths,
    )

    if spec.datapack_paths is not None:
        return list(spec.datapack_paths)
    if spec.source == "auto" and spec.domains is not None:
        return _auto_domain_paths(list(spec.domains))
    ids = spec.module_ids
    if spec.source == "lite" and ids is None:
        ids = cls._LITE_GEO_MODULE_IDS
    return list(
        _resolve_requested_module_paths(list(ids) if ids is not None else None).values()
    )


def _uses_custom_loader(cls: type[Resolver], spec: ResolverSpec) -> bool:
    from resolvekit.core.api.resolver import Resolver

    if cls is Resolver:
        return False
    source = spec.source if spec.source in {"auto", "lite"} else f"from_{spec.source}"
    return any(
        getattr_static(cls, name) is not getattr_static(Resolver, name)
        for name in (
            source,
            "from_modules",
            "from_datapacks",
            "augment",
            "store_for_domain",
        )
    )


def _bind_final_options(resolver: Resolver, options: OpenOptions) -> None:
    """Hand the settings withheld during staging to the next reopen.

    ``resolver`` keeps running with its staged settings. Only its reopening
    options change, so whatever a subclass loader configured carries over. A
    loader that replaced a withheld output, trace or warm-up setting keeps its own.
    """
    current = resolver._open_options()
    current = replace(
        current,
        default_to=options.default_to
        if current.default_to is None
        else current.default_to,
        trace=options.trace if current.trace is False else current.trace,
        warm=current.warm or options.warm,
    )
    # A loader cannot tell that the spec's selection was withheld, so it may have
    # filled in its own default. The explicit selection wins.
    if options.capabilities is not None or options.confidence_threshold is not None:
        current = replace(
            current,
            capabilities=options.capabilities,
            confidence_threshold=options.confidence_threshold,
        )
    resolver._options = current


def open_with_inputs(
    cls: type[Resolver],
    spec: ResolverSpec,
    inputs: Mapping[str, object] | None,
    options: OpenOptions,
    open_base: Callable[[ResolverLoadOptions], Resolver],
) -> Resolver:
    """Bind the final matching and output plan only after all overlays are visible."""
    from resolvekit.core.api.loading.paths import _build_resolver_from_paths
    from resolvekit.core.byod.build import _builder_for_domain
    from resolvekit.core.byod.prepare import (
        prepare_augment_pack,
        prepare_standalone_pack,
    )
    from resolvekit.core.catalogue.opening import finish_open
    from resolvekit.core.catalogue.selection import SharedDirectory

    bindings = validate_input_bindings(spec, inputs)
    if not bindings:
        return open_base(options.factory_kwargs())

    if spec.overlays and _uses_custom_loader(cls, spec):
        # A subclass may transform inputs in a public constructor or augment.
        # Only those overrides require materializing intermediate resolvers.
        tables = freeze_record_inputs(spec, bindings)
        staging = replace(
            options,
            capabilities=None,
            confidence_threshold=None,
            default_to=None,
            warm=False,
            trace=False,
        ).factory_kwargs()
        # Let legacy constructor overrides use their own matching defaults.
        staging.pop("confidence_threshold", None)
        current = (
            cls.from_records(
                tables[spec.records.input], **spec.records._loader_options(), **staging
            )
            if spec.records is not None
            else open_base(staging)
        )
        try:
            for position, layer in enumerate(spec.overlays, start=1):
                if len(current.available_packs) != 1:
                    raise ValueError("Named overlays require a single selected domain")
                if position == len(spec.overlays):
                    # Every layer is visible once this augment reopens, and its
                    # result keeps any state the subclass attaches to it.
                    _bind_final_options(current, options)
                previous = current
                current = current.augment(
                    tables[layer.input], **layer._loader_options()
                )
                if previous is not current:
                    previous.close()
            if previous is not current:
                return current
            # An override that declined the last layer never reopened.
            with current._reserve_files():
                reopened = current._reopen(current._selection, current._open_options())
            current.close()
            return reopened
        except BaseException:
            current.close()
            raise

    with ExitStack() as pending:
        directories: list[SharedDirectory] = []

        def retain(path: Path, cache: bool) -> None:
            if not cache:
                directory = SharedDirectory(path)
                pending.callback(directory.acquire())
                directories.append(directory)

        if spec.records is not None:
            frozen = freeze_record_inputs(spec, bindings)
            source = spec.records
            if not spec.overlays:
                return cls.from_records(
                    frozen[source.input],
                    **source._loader_options(),
                    **options.factory_kwargs(),
                )
            outcome = prepare_standalone_pack(
                data=frozen[source.input], **source._loader_options()
            )
            retain(outcome.pack_dir, source.cache)
            paths: list[str | Path] = [outcome.pack_dir]
            selected = [source.domain]
        else:
            paths = _source_paths(cls, spec)
            selected = list(spec.domains) if spec.domains is not None else None
            frozen = None  # Check the resolved domain before touching overlay inputs.

        def prepare_overlays(
            domains: dict[str, _DomainStores], overlays: dict[str, LoadedDataPack]
        ) -> None:
            if len(domains) != 1:
                raise ValueError(
                    f"Named overlays require a single selected domain, got {tuple(domains)!r}. "
                    "Choose one domain with the domains filter or a narrower base selection."
                )
            domain, stores = next(iter(domains.items()))
            tables = (
                frozen if frozen is not None else freeze_record_inputs(spec, bindings)
            )
            _, normalizer = _builder_for_domain(domain)
            for layer in spec.overlays:
                prep = prepare_augment_pack(
                    data=tables[layer.input],
                    columns=None,
                    loaded_modules={domain: list(stores.bases)},
                    loaded_overlays=list(overlays.values()),
                    store_for_domain=lambda _: stores.merged(normalizer),
                    parents_verified=True,
                    **layer._loader_options(),
                )
                retain(prep.outcome.pack_dir, layer.cache)
                pack = prep.output
                stores.append_overlay(pack, options.sqlite_tuning)
                overlays[pack.module_id] = pack

        cold = replace(options, warm=False).factory_kwargs()
        resolver = _build_resolver_from_paths(
            cls=cls,
            datapack_paths=paths,
            packs=selected,
            prepare_overlays=prepare_overlays,
            **cold,
        )
        return finish_open(resolver, directories, warm=options.warm)
