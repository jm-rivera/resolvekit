"""BYOD build orchestrator.

``build_byod_pack`` is the entry point for both pure-mint (``Resolver.from_records``)
and base-linked overlay (``Resolver.augment``) construction."""

from __future__ import annotations

import itertools
import re
import shutil
import unicodedata
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from resolvekit.core.byod.cache import (
    BuildTally,
    byod_build_identity,
    cache_key_for_build,
    cached_pack_dir,
    commit_build,
    prepare_build_dir,
    read_cached_tally,
    write_cache_manifest,
)
from resolvekit.core.byod.intake import RecordSchema
from resolvekit.core.datapack import ByodOverlayMetadata, DataPackLoader, LoadedDataPack
from resolvekit.core.linking import Normalizer
from resolvekit.core.linking.base_linker import NameLinkKey
from resolvekit.core.overlay_loader import OverlayLoader, is_legacy_byod
from resolvekit.core.util.normalization import NormalizationError, TextNormalizer

if TYPE_CHECKING:
    from resolvekit.core.store.interface import EntityStore
    from resolvekit.shared.build.base_builder import ByodWriteMode

# ---------------------------------------------------------------------------
# Custom build-time normalizer
# ---------------------------------------------------------------------------


class _CustomBuildNormalizer:
    """Build-time normalizer for the custom domain.

    Applies NFC + casefold + whitespace collapse — matching the query-time
    ``CUSTOM_NORMALIZATION_PROFILE`` in ``packs/custom/pack.py`` exactly.
    Using NFKC here would decompose compatibility characters (™ → TM, ² → 2,
    ℠ → SM, etc.) at build time while the query side preserves them, making
    labels with those characters unreachable by their stored form.
    """

    _WHITESPACE = re.compile(r"\s+")

    def normalize_name(self, value: str) -> str:
        result = unicodedata.normalize("NFC", value)
        result = self._WHITESPACE.sub(" ", result).strip()
        return result.casefold()

    def normalize_code(self, system: str, value: str) -> str:
        return value.strip().casefold()


# ---------------------------------------------------------------------------
# Builder registry
# ---------------------------------------------------------------------------


def _builder_class(domain: str) -> type:
    """Return the builder class for *domain*.

    The build-time normalizer must match the domain's query-time normalizer
    so codes round-trip correctly.
    """
    if domain == "geo":
        from resolvekit.packs.geo.build.builder import GeoDataPackBuilder

        return GeoDataPackBuilder
    if domain == "org":
        from resolvekit.packs.org.build.builder import OrgDataPackBuilder

        return OrgDataPackBuilder
    # "custom" and any future domains fall through to the generic builder.
    from resolvekit.core.byod.builder import GenericDataPackBuilder

    return GenericDataPackBuilder


def _domain_normalizer(domain: str) -> Normalizer:
    """Return the build-time normalizer for *domain*."""
    if domain == "geo":
        from resolvekit.packs.geo.normalizer import GeoNormalizer

        return GeoNormalizer()
    if domain == "org":
        from resolvekit.packs.org.normalizer import OrgNormalizer

        return OrgNormalizer()
    return _CustomBuildNormalizer()


# ---------------------------------------------------------------------------
# Build outcome
# ---------------------------------------------------------------------------


class ByodBuildOutcome(NamedTuple):
    """Result of a ``build_byod_pack`` call.

    Attributes:
        pack_dir: Path to the finished pack directory.
        linked: Rows linked to an existing base entity.
        minted: Rows minted as new entities.
        skipped: Unlinked rows silently dropped (``on_miss="skip"``).
        ambiguous: Rows with >1 base match (always skipped).
        errors: Diagnostic messages collected during the build.
    """

    pack_dir: Path
    linked: int
    minted: int
    skipped: int
    ambiguous: int
    errors: list[str]
    verified_pack: LoadedDataPack | None = None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def build_byod_pack(
    *,
    records: list[dict[str, Any]],
    schema: RecordSchema,
    domain: str,
    namespace: str,
    pack_type: str,
    base_paths: list[Path] | None = None,
    base_module_ids: list[str] | None = None,
    link_on: list[str] | None = None,
    on_miss: str = "skip",
    cache: bool = True,
    base_packs: list[LoadedDataPack] | None = None,
    parents: list[LoadedDataPack] | None = None,
    borrowed_store: EntityStore | None = None,
) -> ByodBuildOutcome:
    """Build a BYOD DataPack directory from normalised records.

    Called by both ``Resolver.from_records`` (``pack_type="base"``,
    ``base_paths=None``, all rows mint) and ``Resolver.augment``
    (``pack_type="overlay"``, ``borrowed_store`` given).

    Args:
        records: Raw row dicts from ``read_records``.
        schema: Resolved ``RecordSchema`` for the row set.
        domain: Domain string — selects the builder and normalizer.
        namespace: Entity-ID prefix (e.g. ``"my_cities"``).
        pack_type: ``"base"`` or ``"overlay"``.
        base_paths: Datapack directories forming the base composition (overlay
            only; ``None`` for base packs).
        base_module_ids: Module IDs in the base composition (written into
            overlay metadata).
        link_on: Ordered list of systems to try for linking.  ``None`` or
            ``[]`` means pure-mint (all rows become new entities).
        on_miss: ``"mint"`` | ``"skip"`` | ``"error"`` — behaviour for rows
            that don't link.
        cache: Whether to cache the built pack.  ``False`` builds to a fresh
            temp dir kept for the resolver's lifetime.
        base_packs: Already loaded base artifact snapshots, in lookup order.
        parents: Prior overlay artifacts in visible composition order.
        borrowed_store: Live read-only catalogue used by public augmentation.

    Returns:
        A ``ByodBuildOutcome`` with the pack directory and tally counters.
    """
    resolved_link_on: list[str] = list(link_on) if link_on else []

    key_options: dict[str, Any] = {
        "link_on": resolved_link_on,
        "on_miss": on_miss,
        "pack_type": pack_type,
        "base_module_ids": base_module_ids or [],
    }

    if base_packs is None:
        loader = DataPackLoader()
        base_packs = [loader.load(path) for path in base_paths or ()]
    mode: ByodWriteMode
    if borrowed_store is not None:
        mode = "verified"
    elif pack_type == "overlay" and base_packs:
        mode = "legacy"
    else:
        mode = "standalone"
    parents = parents or []
    for pack in parents:
        if is_legacy_byod(pack.metadata):
            raise ValueError(
                f"Unverified legacy BYOD overlay {pack.module_id!r}. "
                "Rebuild it from its original rows and verified parents before augmenting."
            )
    if mode == "verified":
        key_options["verified_overlay"] = True
        key_options["parents"] = [
            pack.content.model_dump(mode="json") for pack in parents
        ]
    inputs = [*base_packs, *parents]
    for pack in inputs:
        pack.assert_unchanged()

    def validate_output(path: Path) -> LoadedDataPack | None:
        pack = None
        if mode == "verified":
            pack = DataPackLoader().load(path)
            if pack.metadata.byod is None:
                raise ValueError(f"Missing verified BYOD metadata at {path}")
            OverlayLoader().validate_stack(
                {base.module_id: base for base in base_packs}, [*parents, pack]
            )
        for source in inputs:
            source.assert_unchanged()
        return pack

    identity = byod_build_identity(
        records=records,
        schema=schema,
        domain=domain,
        namespace=namespace,
        pack_type=pack_type,
        options=key_options,
        base_identity=[pack.content for pack in base_packs],
    )
    key = cache_key_for_build(identity)

    if cache:
        hit_dir = cached_pack_dir(key)
        if hit_dir.exists():
            verified_pack = validate_output(hit_dir)
            tally = read_cached_tally(hit_dir, key, len(records))
            if tally is not None:
                if verified_pack is not None:
                    verified_pack.assert_unchanged()
                return ByodBuildOutcome(hit_dir, *_report_fields(tally), verified_pack)

    build_dir, final_dir = prepare_build_dir(key, cache=cache)

    try:
        tally = _run_build(
            records=records,
            schema=schema,
            domain=domain,
            namespace=namespace,
            pack_type=pack_type,
            mode=mode,
            base_packs=base_packs,
            base_module_ids=base_module_ids,
            resolved_link_on=resolved_link_on,
            on_miss=on_miss,
            build_dir=build_dir,
            identity=identity,
            parents=parents,
            borrowed_store=borrowed_store,
        )
        verified_pack = validate_output(build_dir)
        if final_dir is None:
            return ByodBuildOutcome(build_dir, *_report_fields(tally), verified_pack)

        write_cache_manifest(build_dir, key, tally)
        for pack in inputs:
            pack.assert_unchanged()
        commit_build(build_dir, final_dir)
        verified_pack = validate_output(final_dir)
        winner = read_cached_tally(final_dir, key, len(records))
        if winner is None:
            raise ValueError(f"Published BYOD cache entry is missing: {final_dir}")
        if verified_pack is not None:
            verified_pack.assert_unchanged()
        return ByodBuildOutcome(final_dir, *_report_fields(winner), verified_pack)
    except BaseException:
        shutil.rmtree(build_dir, ignore_errors=True)
        raise
    finally:
        if final_dir is not None:
            shutil.rmtree(build_dir, ignore_errors=True)


def _report_fields(tally: BuildTally) -> tuple[int, int, int, int, list[str]]:
    return tally.linked, tally.minted, tally.skipped, tally.ambiguous, tally.errors


# ---------------------------------------------------------------------------
# Internal build runner
# ---------------------------------------------------------------------------


def _run_build(
    *,
    records: list[dict[str, Any]],
    schema: RecordSchema,
    domain: str,
    namespace: str,
    pack_type: str,
    mode: ByodWriteMode,
    base_packs: list[LoadedDataPack],
    base_module_ids: list[str] | None,
    resolved_link_on: list[str],
    on_miss: str,
    build_dir: Path,
    identity: str,
    parents: list[LoadedDataPack],
    borrowed_store: EntityStore | None,
) -> BuildTally:
    """Execute the build inside *build_dir* and return tallies."""
    verified = mode == "verified"
    normalizer = _domain_normalizer(domain)

    builder_cls = _builder_class(domain)
    with builder_cls(output_dir=build_dir) as builder:
        valid_systems = builder.configure_byod(
            mode,
            normalizer=normalizer,
            base_snapshots=[pack.sqlite_snapshot for pack in base_packs]
            if mode == "legacy"
            else (),
        )
        if verified:
            assert borrowed_store is not None
            valid_systems = borrowed_store.code_systems()

        builder.create_database()

        linked = 0
        minted = 0
        skipped = 0
        ambiguous = 0
        errors: list[str] = []
        created_ids: dict[str, None] = {}

        reserved_seeds = (
            {
                seed
                for row in records
                if (seed := schema.entity_id_seed(row)) is not None
            }
            if pack_type == "base" or verified
            else set()
        )
        counter = itertools.count()
        scope = f"{identity[:24]}-" if verified else ""

        def allocate_id(seed: str | None) -> str:
            if seed is not None:
                entity_id = f"{namespace}/{seed}"
                if (
                    borrowed_store is not None
                    and borrowed_store.get_entity(entity_id) is not None
                ):
                    raise ValueError(f"Cannot mint existing entity {entity_id!r}")
                return entity_id
            for index in counter:
                generated = f"{scope}{index}"
                entity_id = f"{namespace}/{generated}"
                if generated in reserved_seeds:
                    continue
                if (
                    borrowed_store is None
                    or borrowed_store.get_entity(entity_id) is None
                ):
                    return entity_id
            raise RuntimeError("Entity ID allocator exhausted")

        query_normalizer = None
        if domain == "org":
            from resolvekit.packs.org.pack import ORG_NORMALIZATION_PROFILE

            query_normalizer = TextNormalizer(ORG_NORMALIZATION_PROFILE)

        def name_forms(name: str) -> tuple[str, ...]:
            stored = normalizer.normalize_name(name)
            if query_normalizer is not None:
                try:
                    return tuple(
                        dict.fromkeys(
                            filter(None, (query_normalizer.normalize(name), stored))
                        )
                    )
                except NormalizationError:
                    pass
            return (stored,) if stored else ()

        for row_index, row in enumerate(records):
            record = schema.row_to_record(row, normalizer=normalizer)

            # Guard: minting requires a non-empty name. Raise early so the error
            # message names the row and column rather than surfacing an opaque
            # RuntimeError from the builder internals.
            canonical_name = record.canonical_name
            if canonical_name is None and not resolved_link_on:
                name_cols = schema.names
                col_hint = name_cols[0] if len(name_cols) == 1 else str(name_cols)
                raise ValueError(
                    f"record {row_index}: {col_hint!r} is empty — "
                    "every record must have a non-empty name"
                )

            if verified and canonical_name is None and len(record.aliases) == 1:
                canonical_name = record.aliases[0]
            forms = name_forms(canonical_name) if canonical_name is not None else ()
            # Older org packs store names under the build normalizer's key, so
            # a name link tries the current key before that legacy key.
            name_value_norm: tuple[str, ...] | NameLinkKey = forms
            if canonical_name is not None and len(forms) == 2:
                name_value_norm = NameLinkKey(
                    current=forms[0], legacy=forms[1], original=canonical_name
                )
            link_keys = resolved_link_on
            if not verified:
                link_keys = [
                    s for s in resolved_link_on if s == "name" or s in record.codes
                ]

            # Build the alias names list.
            names: list[dict[str, Any]] = [
                {
                    "name_kind": "alias",
                    "value": alias,
                    "value_norm": alias_forms[0],
                    "is_preferred": False,
                }
                for alias in record.aliases
                if (alias_forms := name_forms(alias))
            ]

            # A row's name stands in for a name only on a minted entity; a
            # linked row keeps the base entity's name and type.
            try:
                result = builder.link_and_add(
                    codes=record.codes,
                    names=names or None,
                    attrs=record.attrs or None,
                    link_keys=link_keys,
                    name_value_norm=name_value_norm,
                    valid_systems=valid_systems,
                    on_miss=on_miss,
                    mint_entity_id=partial(allocate_id, record.entity_id_seed),
                    mint_canonical_name=canonical_name,
                    mint_canonical_name_norm=forms[0] if forms else None,
                    mint_entity_type=record.entity_type or domain,
                    borrowed_store=borrowed_store,
                    lookup_codes=record.lookup_codes if verified else None,
                )
            except ValueError as exc:
                if not verified:
                    raise
                raise ValueError(f"record {row_index}: {exc}") from exc

            if result.action == "link":
                linked += 1
            elif result.action == "mint":
                minted += 1
                if result.entity_id is not None:
                    created_ids[result.entity_id] = None
            elif result.status == "ambiguous":
                ambiguous += 1
            else:
                skipped += 1
                if result.status == "invalid_key":
                    errors.append(f"record {row_index}: {result.message}")

        builder.finalize()

        if pack_type == "overlay":
            byod = None
            suffix = identity[:12]
            if verified:
                suffix = identity[:24]
                base_module_ids = [pack.module_id for pack in base_packs]
                byod = ByodOverlayMetadata(
                    version=1,
                    base=tuple(pack.content for pack in base_packs),
                    parents=tuple(pack.content for pack in parents),
                    created_ids=tuple(created_ids),
                )
            builder.build_overlay_metadata(
                datapack_id=f"{namespace}-byod-{suffix}",
                source_datasets=[namespace],
                link_keys=resolved_link_on,
                base_module_ids=base_module_ids or [],
                allow_new_entities=True,
                byod=byod,
            )
        else:
            datapack_id = f"{namespace}-byod"
            builder.build_metadata(
                datapack_id=datapack_id,
                source_datasets=[namespace],
                module_id=namespace,
            )

    return BuildTally(
        linked=linked,
        minted=minted,
        skipped=skipped,
        ambiguous=ambiguous,
        errors=errors,
    )
