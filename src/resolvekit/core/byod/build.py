"""BYOD build orchestrator.

``build_byod_pack`` is the entry point for both pure-mint (``Resolver.from_records``)
and base-linked overlay (``Resolver.augment``) construction."""

from __future__ import annotations

import itertools
import re
import shutil
import unicodedata
from pathlib import Path
from typing import Any, NamedTuple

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
from resolvekit.core.datapack import DataPackLoader, LoadedDataPack
from resolvekit.core.linking import Normalizer
from resolvekit.core.linking.base_linker import BaseLinker, NameLinkKey
from resolvekit.core.util.normalization import NormalizationError, TextNormalizer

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
    """Return a normalizer instance for *domain* (used on the pure-mint path).

    Wires only the normalizer without opening a base store.
    """
    if domain == "geo":
        from resolvekit.packs.geo.normalizer import GeoNormalizer

        return GeoNormalizer()
    if domain == "org":
        from resolvekit.packs.org.normalizer import OrgNormalizer

        return OrgNormalizer()
    return _CustomBuildNormalizer()


def _normalize_stored_name(
    value: str, build_normalizer: Normalizer, query_normalizer: TextNormalizer | None
) -> str:
    if query_normalizer is not None:
        try:
            return query_normalizer.normalize(value)
        except NormalizationError:
            # Keep accepting labels the query profile reduces to an empty string.
            pass
    return build_normalizer.normalize_name(value)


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
) -> ByodBuildOutcome:
    """Build a BYOD DataPack directory from normalised records.

    Called by both ``Resolver.from_records`` (``pack_type="base"``,
    ``base_paths=None``, all rows mint) and ``Resolver.augment``
    (``pack_type="overlay"``, ``base_paths`` given).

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
    for pack in base_packs:
        pack.assert_unchanged()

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
        tally = read_cached_tally(hit_dir, key, len(records))
        if tally is not None:
            for pack in base_packs:
                pack.assert_unchanged()
            return ByodBuildOutcome(hit_dir, *_report_fields(tally))

    build_dir, final_dir = prepare_build_dir(key, cache=cache)

    try:
        tally = _run_build(
            records=records,
            schema=schema,
            domain=domain,
            namespace=namespace,
            pack_type=pack_type,
            base_packs=base_packs,
            base_module_ids=base_module_ids,
            resolved_link_on=resolved_link_on,
            on_miss=on_miss,
            build_dir=build_dir,
            identity=identity,
        )
        if final_dir is None:
            for pack in base_packs:
                pack.assert_unchanged()
            return ByodBuildOutcome(build_dir, *_report_fields(tally))

        write_cache_manifest(build_dir, key, tally)
        for pack in base_packs:
            pack.assert_unchanged()
        commit_build(build_dir, final_dir)
        winner = read_cached_tally(final_dir, key, len(records))
        if winner is None:
            raise ValueError(f"Published BYOD cache entry is missing: {final_dir}")
        for pack in base_packs:
            pack.assert_unchanged()
        return ByodBuildOutcome(final_dir, *_report_fields(winner))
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
    base_packs: list[LoadedDataPack],
    base_module_ids: list[str] | None,
    resolved_link_on: list[str],
    on_miss: str,
    build_dir: Path,
    identity: str,
) -> BuildTally:
    """Execute the build inside *build_dir* and return tallies."""
    is_augment = pack_type == "overlay" and bool(base_packs)

    builder_cls = _builder_class(domain)
    with builder_cls(output_dir=build_dir) as builder:
        builder._normalizer = _domain_normalizer(domain)

        if is_augment:
            builder._open_base_stores([pack.sqlite_snapshot for pack in base_packs])
            builder._linker = BaseLinker()
            assert builder._base_store is not None
            valid_systems: frozenset[str] | None = builder._base_store.code_systems()
        else:
            valid_systems = None

        query_normalizer = None
        if domain == "org":
            from resolvekit.packs.org.pack import ORG_NORMALIZATION_PROFILE

            query_normalizer = TextNormalizer(ORG_NORMALIZATION_PROFILE)

        builder.create_database()

        linked = 0
        minted = 0
        skipped = 0
        ambiguous = 0
        errors: list[str] = []

        # Auto-sequence counter for rows without an id.
        reserved_seeds = (
            {
                seed
                for row in records
                if (seed := schema.entity_id_seed(row)) is not None
            }
            if pack_type == "base"
            else set()
        )
        counter = (
            str(index)
            for index in itertools.count()
            if str(index) not in reserved_seeds
        )

        for row_index, row in enumerate(records):
            record = schema.row_to_record(row, normalizer=builder._normalizer)

            # Determine the entity_id seed.
            seed = (
                record.entity_id_seed
                if record.entity_id_seed is not None
                else next(counter)
            )
            mint_entity_id = f"{namespace}/{seed}"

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

            # Preserve link_on order; include a key only when it is the "name"
            # sentinel or the record actually carries a value for that code system.
            link_keys: list[str] = [
                s for s in resolved_link_on if s == "name" or s in record.codes
            ]

            canonical_name_norm: str | None = None
            name_value_norm: str | NameLinkKey | None = None
            if canonical_name is not None:
                canonical_name_norm = _normalize_stored_name(
                    canonical_name, builder._normalizer, query_normalizer
                )
                if "name" in link_keys:
                    # Older org packs use the deduplication normalizer for names.
                    legacy_name_norm = builder._normalizer.normalize_name(
                        canonical_name
                    )
                    name_value_norm = canonical_name_norm
                    if legacy_name_norm != canonical_name_norm:
                        name_value_norm = NameLinkKey(
                            current=canonical_name_norm,
                            legacy=legacy_name_norm,
                            original=canonical_name,
                        )

            # Keep the first spelling of each normalized alias.
            aliases_by_norm: dict[str, str] = {}
            for alias in record.aliases:
                alias_norm = _normalize_stored_name(
                    alias, builder._normalizer, query_normalizer
                )
                aliases_by_norm.setdefault(alias_norm, alias)
            names = [
                {"name_kind": "alias", "value": alias, "value_norm": alias_norm}
                for alias_norm, alias in aliases_by_norm.items()
            ]

            # Pass raw record.codes; link_and_add and storage layers normalize independently.
            # An augment record's name is an alias or code column standing in for a
            # name, so it names only a minted entity.
            result = builder.link_and_add(
                codes=record.codes,
                names=names if names else None,
                attrs=record.attrs if record.attrs else None,
                link_keys=link_keys,
                name_value_norm=name_value_norm,
                valid_systems=valid_systems,
                on_miss=on_miss,
                mint_entity_id=mint_entity_id,
                mint_canonical_name=canonical_name,
                mint_canonical_name_norm=canonical_name_norm,
                mint_entity_type=record.entity_type or domain,
            )

            if result.is_success:
                # Minted entities have entity_id == mint_entity_id; otherwise linked.
                if result.entity_id == mint_entity_id:
                    minted += 1
                else:
                    linked += 1
            elif result.status == "ambiguous":
                ambiguous += 1
            else:
                # not_found / invalid_key with on_miss="skip"
                skipped += 1

        builder.finalize()

        # Write metadata appropriate to the pack type.
        # Overlay ids embed a content-hash suffix so that two overlays in the same
        # namespace get distinct module_ids and can coexist in _load_and_separate_datapacks
        # (which keys overlay_packs by module_id; without the suffix the second overlay
        # silently overwrites the first).  Same content → same key → same id, so caching
        # still works.  Base packs keep the plain "<namespace>-byod" id (the caller
        # controls namespace and intentionally reuses that id across base rebuilds).
        if pack_type == "overlay":
            datapack_id = f"{namespace}-byod-{identity[:12]}"
            builder.build_overlay_metadata(
                datapack_id=datapack_id,
                source_datasets=[namespace],
                link_keys=resolved_link_on,
                base_module_ids=base_module_ids or [],
                allow_new_entities=True,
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
