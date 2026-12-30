"""Base builder for DataPacks."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, cast

from resolvekit._core.datapack import (
    ENTITY_SCHEMA_VERSION,
    NORMALIZER_VERSION,
    ArtifactFile,
    ByodOverlayMetadata,
    DataPackMetadata,
)
from resolvekit._core.util.lookup_input import coerce_lookup_input
from resolvekit._shared.build.schema import SCHEMA_SQL
from resolvekit._shared.build.spelling import build_symspell_dictionary

if TYPE_CHECKING:
    from resolvekit._core.linking.base_linker import NameLinkKey
    from resolvekit._core.linking.linker import LinkResult
    from resolvekit._core.store.interface import EntityStore


type ByodWriteMode = Literal["standalone", "verified"]


class _RowWrite(NamedTuple):
    codes: dict[str, str]
    looked_up: dict[str, str]
    canonical_name: str
    canonical_name_norm: str
    entity_type: str
    write_canonical: bool


class BaseDataPackBuilder:
    """Base class for builder DataPack artifacts.

    Creates:
    - SQLite database with entities, names, codes, relations
    - FTS5 index for full-text search
    - Optional SymSpell dictionary
    - metadata.json with versioning info
    """

    DOMAIN_PACK_ID: str | None = None
    FEATURE_SCHEMA_VERSION: str | None = None

    SCHEMA_SQL = SCHEMA_SQL

    def __init__(self, output_dir: str | Path) -> None:
        self._output_dir = Path(output_dir)
        self._output_dir.mkdir(parents=True, exist_ok=True)
        self._db_path: Path | None = None
        self._conn: sqlite3.Connection | None = None
        self._linker: Any = None
        self._normalizer: Any = None
        self._byod_write_mode: ByodWriteMode | None = None
        self._spelling_dictionary: Path | None = None
        # Track entity_ids written in this build: when a row links to an
        # entity already seen (e.g. two input rows for one base entity), skip
        # add_entity. The canonical name and type from the first occurrence
        # win. Codes and names still accumulate onto the entity.
        self._written_entity_ids: set[str] = set()
        self._written_aliases: set[tuple[str, str, str, str]] = set()

    def configure_byod(self, mode: ByodWriteMode, *, normalizer: Any) -> None:
        """Set the BYOD row policy.

        ``"verified"`` rows link to the store given to ``link_and_add``.
        ``"standalone"`` rows are minted without linking.
        """
        from resolvekit._core.linking.base_linker import BaseLinker

        if self._byod_write_mode is not None:
            raise RuntimeError("Builder already configured for linking")
        self._byod_write_mode = mode
        self._normalizer = normalizer
        if mode == "verified":
            self._linker = BaseLinker()

    def create_database(self, db_name: str = "entities.sqlite") -> Path:
        """Create SQLite database with schema."""
        self._db_path = self._output_dir / db_name
        self._conn = sqlite3.connect(self._db_path)
        self._conn.execute("PRAGMA foreign_keys=ON")
        # Write-optimized pragmas for bulk inserts
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA cache_size=-64000")  # 64MB
        self._conn.execute("PRAGMA temp_store=MEMORY")
        self._conn.executescript(self.SCHEMA_SQL)
        self._conn.commit()
        self._written_entity_ids = set()
        self._written_aliases.clear()
        return self._db_path

    def add_entity(
        self,
        entity_id: str,
        entity_type: str,
        canonical_name: str,
        canonical_name_norm: str,
        valid_from: str | None = None,
        valid_until: str | None = None,
        attrs: dict[str, Any] | None = None,
        *,
        _write_canonical: bool = True,
    ) -> None:
        """Add an entity to the database."""
        if not self._conn:
            raise RuntimeError("Database not created. Call create_database first.")

        self._conn.execute(
            """
            INSERT INTO entities (
                entity_id, entity_type, canonical_name, canonical_name_norm,
                valid_from, valid_until, attrs_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entity_id,
                entity_type,
                canonical_name,
                canonical_name_norm,
                valid_from,
                valid_until,
                json.dumps(attrs) if attrs else None,
            ),
        )

        if _write_canonical:
            self._conn.execute(
                """
                INSERT INTO names (
                    entity_id, name_kind, value, value_norm, lang, script, is_preferred
                ) VALUES (?, 'canonical', ?, ?, '', '', 1)
                """,
                (entity_id, canonical_name, canonical_name_norm),
            )

    def add_name(
        self,
        entity_id: str,
        name_kind: str,
        value: str,
        value_norm: str,
        lang: str | None = None,
        script: str | None = None,
        is_preferred: bool = False,
    ) -> None:
        """Add a name variant to the database."""
        if not self._conn:
            raise RuntimeError("Database not created. Call create_database first.")

        self._conn.execute(
            """
            INSERT INTO names (
                entity_id, name_kind, value, value_norm, lang, script, is_preferred
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(entity_id, name_kind, value_norm, lang, script) DO NOTHING
            """,
            (
                entity_id,
                name_kind,
                value,
                value_norm,
                lang or "",
                script or "",
                int(is_preferred),
            ),
        )

    def add_code(
        self,
        entity_id: str,
        system: str,
        value: str,
        value_norm: str,
        *,
        replace: bool = True,
    ) -> None:
        """Add a code, in place of the entity's code in *system* if *replace*."""
        if not self._conn:
            raise RuntimeError("Database not created. Call create_database first.")

        self._conn.execute(
            f"""
            INSERT OR {"REPLACE" if replace else "IGNORE"}
            INTO codes (entity_id, system, value, value_norm)
            VALUES (?, ?, ?, ?)
            """,
            (entity_id, system, value, value_norm),
        )

    def add_relation(
        self,
        entity_id: str,
        relation_type: str,
        target_id: str,
        *,
        valid_from: str | None = None,
        valid_until: str | None = None,
    ) -> None:
        """Add a relation to the database.

        Args:
            entity_id: Source entity ID.
            relation_type: Relation type (e.g., "member_of", "contained_in").
            target_id: Target entity ID.
            valid_from: ISO-8601 date string (nullable; "always valid from start" when None).
            valid_until: ISO-8601 date string (nullable; "no expiry" when None).
                Half-open right: a country with ``valid_until="2020-02-01"`` is a
                member through 2020-01-31 and not from 2020-02-01 onward.
        """
        if not self._conn:
            raise RuntimeError("Database not created. Call create_database first.")

        self._conn.execute(
            """
            INSERT INTO relations (entity_id, relation_type, target_id, valid_from, valid_until)
            VALUES (?, ?, ?, ?, ?)
            """,
            (entity_id, relation_type, target_id, valid_from, valid_until),
        )

    def finalize(self) -> None:
        """Finalize the database by rebuilding FTS index."""
        if not self._conn:
            raise RuntimeError("Database not created. Call create_database first.")

        self._conn.execute(
            """
            INSERT INTO names_fts(names_fts) VALUES('rebuild')
            """
        )
        self._conn.commit()

    def write_spelling_dictionary(self) -> None:
        """Write the dictionary of the stored names, which the metadata then declares.

        Call it after ``finalize`` and before the metadata is built.
        """
        if self._db_path is None:
            raise RuntimeError("Database not created. Call create_database first.")
        path = self._output_dir / "symspell.txt"
        # A word of an added name ("Columbia" in "Columbia Road Clinic") would be an
        # exact term, and hide a loaded name that is one letter away.
        build_symspell_dictionary(self._db_path, path, include_words=False)
        self._spelling_dictionary = path

    def _build_metadata(
        self,
        *,
        pack_type: Literal["base", "overlay", "byod_overlay"],
        datapack_id: str,
        source_datasets: list[str],
        domain_pack_id: str | None,
        feature_schema_version: str | None,
        module_id: str | None,
        module_dependencies: list[str] | None,
        link_keys: list[str] | None = None,
        base_module_ids: list[str] | None = None,
        allow_new_entities: bool = False,
        byod: ByodOverlayMetadata | None = None,
        byod_missing_declared_id: bool = False,
        declared_outputs: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Construct, write, and return the DataPackMetadata dict for either pack type."""
        pack_id = domain_pack_id or self.DOMAIN_PACK_ID
        if pack_id is None:
            raise ValueError("domain_pack_id must be provided for this builder")

        overlay_kwargs: dict[str, Any] = (
            {
                "link_keys": link_keys,
                "base_module_ids": base_module_ids,
                "allow_new_entities": allow_new_entities,
                "byod": byod,
            }
            if pack_type != "base"
            else {}
        )

        artifacts = checksums = None
        if (dictionary := self._spelling_dictionary) is not None:
            artifacts = {"symspell": dictionary.name}
            checksums = {"symspell": ArtifactFile.observe(dictionary).digest}

        metadata = DataPackMetadata(
            datapack_id=datapack_id,
            module_id=module_id or datapack_id,
            domain_pack_id=pack_id,
            module_dependencies=module_dependencies or [],
            entity_schema_version=ENTITY_SCHEMA_VERSION,
            feature_schema_version=feature_schema_version
            or self.FEATURE_SCHEMA_VERSION
            or f"{pack_id}.features.v1",
            normalizer_version=NORMALIZER_VERSION,
            artifacts=artifacts,
            checksums=checksums,
            # The content digest covers these versions, and overlays take the IDs of
            # their records from it. So the dictionary is not named here.
            index_versions={
                "fts": "fts5",
                "symspell": None,
            },
            build_timestamp=_utc_now_iso(),
            source_datasets=source_datasets,
            pack_type=pack_type,
            store_type="sqlite",
            store_file="entities.sqlite",
            byod_missing_declared_id=byod_missing_declared_id,
            declared_outputs=declared_outputs,
            **overlay_kwargs,
        )
        metadata.to_file(self._output_dir / "metadata.json")
        return metadata.model_dump(mode="python")

    def build_metadata(
        self,
        datapack_id: str,
        source_datasets: list[str],
        domain_pack_id: str | None = None,
        feature_schema_version: str | None = None,
        module_id: str | None = None,
        module_dependencies: list[str] | None = None,
        *,
        byod_missing_declared_id: bool = False,
        declared_outputs: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Build metadata for the datapack."""
        return self._build_metadata(
            pack_type="base",
            datapack_id=datapack_id,
            source_datasets=source_datasets,
            domain_pack_id=domain_pack_id,
            feature_schema_version=feature_schema_version,
            module_id=module_id,
            module_dependencies=module_dependencies,
            byod_missing_declared_id=byod_missing_declared_id,
            declared_outputs=declared_outputs,
        )

    def build_overlay_metadata(
        self,
        datapack_id: str,
        source_datasets: list[str],
        link_keys: list[str],
        base_module_ids: list[str] | None = None,
        domain_pack_id: str | None = None,
        feature_schema_version: str | None = None,
        allow_new_entities: bool = False,
        module_id: str | None = None,
        module_dependencies: list[str] | None = None,
        *,
        byod: ByodOverlayMetadata | None = None,
        declared_outputs: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Build metadata for an overlay datapack.

        Args:
            datapack_id: Unique identifier for this overlay pack.
            domain_pack_id: Domain pack this overlay belongs to (e.g., "geo").
            base_module_ids: Module IDs in the base composition this overlay extends.
            source_datasets: List of source dataset identifiers.
            link_keys: Code systems used for entity linking (e.g., ["iso3"]).
            feature_schema_version: Optional schema version override.
            allow_new_entities: Whether this overlay can introduce new entities.

        Returns:
            The metadata dict that was written to metadata.json.

        Raises:
            ValueError: If base_module_ids is empty.
        """
        resolved_base_module_ids = list(base_module_ids or [])
        resolved_base_module_ids = list(dict.fromkeys(resolved_base_module_ids))

        if not resolved_base_module_ids:
            raise ValueError("base_module_ids must not be empty")

        return self._build_metadata(
            pack_type="byod_overlay" if byod is not None else "overlay",
            datapack_id=datapack_id,
            source_datasets=source_datasets,
            domain_pack_id=domain_pack_id,
            feature_schema_version=feature_schema_version,
            module_id=module_id,
            module_dependencies=module_dependencies,
            link_keys=link_keys,
            base_module_ids=resolved_base_module_ids,
            allow_new_entities=allow_new_entities,
            byod=byod,
            declared_outputs=declared_outputs,
        )

    def _write_row(
        self,
        entity_id: str,
        codes: dict[str, str],
        looked_up: dict[str, str],
        names: list[dict] | None,
        attrs: dict[str, Any] | None,
        *,
        canonical_name: str,
        canonical_name_norm: str,
        entity_type: str,
        valid_from: str | None,
        valid_until: str | None,
        write_canonical: bool = True,
    ) -> None:
        """Write entity, codes, and names to the database.

        Used by both linked and minted paths in ``link_and_add``.
        Requires ``_normalizer`` to be set and ``_conn`` to be open.

        If *entity_id* was already written (two rows link to the same base
        entity, or repeat one explicit mint ID), skip the entity insert. The
        first occurrence's canonical name and type are preserved, attributes
        merge first-value-wins, the first row with dates gives them, and codes and
        names accumulate from this row. A value of *looked_up* is stored only if the
        entity has no code in its system.
        """
        if entity_id not in self._written_entity_ids:
            self.add_entity(
                entity_id=entity_id,
                entity_type=entity_type,
                canonical_name=canonical_name,
                canonical_name_norm=canonical_name_norm,
                valid_from=valid_from,
                valid_until=valid_until,
                attrs=attrs,
                _write_canonical=write_canonical,
            )
            self._written_entity_ids.add(entity_id)
        elif attrs or valid_from or valid_until:
            assert self._conn is not None
            previous = self._conn.execute(
                "SELECT attrs_json FROM entities WHERE entity_id = ?", (entity_id,)
            ).fetchone()[0]
            merged = (attrs or {}) | (
                json.loads(previous) if previous is not None else {}
            )
            self._conn.execute(
                "UPDATE entities SET attrs_json = ? WHERE entity_id = ?",
                (json.dumps(merged) if merged else None, entity_id),
            )
            # The two dates are one value, so they come from one row.
            self._conn.execute(
                "UPDATE entities SET valid_from = ?, valid_until = ? "
                "WHERE entity_id = ? AND valid_from IS NULL AND valid_until IS NULL",
                (valid_from, valid_until, entity_id),
            )

        for system, value in codes.items():
            norm_value = self._normalizer.normalize_code(system, value)
            self.add_code(
                entity_id=entity_id,
                system=system,
                value=value,
                value_norm=norm_value,
            )
        for system, value in looked_up.items():
            self.add_code(
                entity_id=entity_id,
                system=system,
                value=value,
                value_norm=self._normalizer.normalize_code(system, value),
                replace=False,
            )

        if names:
            for name in names:
                if name["name_kind"] == "alias":
                    key = (
                        entity_id,
                        name["value_norm"],
                        name.get("lang") or "",
                        name.get("script") or "",
                    )
                    if key in self._written_aliases:
                        continue
                    self._written_aliases.add(key)
                self.add_name(
                    entity_id=entity_id,
                    name_kind=name["name_kind"],
                    value=name["value"],
                    value_norm=name["value_norm"],
                    lang=name.get("lang"),
                    script=name.get("script"),
                    is_preferred=name.get("is_preferred", False),
                )

    def link_and_add(
        self,
        codes: dict[str, str],
        canonical_name: str | None = None,
        canonical_name_norm: str | None = None,
        entity_type: str | None = None,
        valid_from: str | None = None,
        valid_until: str | None = None,
        attrs: dict[str, Any] | None = None,
        names: list[dict] | None = None,
        link_keys: list[str] | None = None,
        *,
        name_value_norm: str | tuple[str, ...] | NameLinkKey | None = None,
        valid_systems: frozenset[str] | None = None,
        on_miss: Literal["mint", "skip", "error"] = "skip",
        mint_entity_id: str | Callable[[], str] | None = None,
        mint_canonical_name: str | None = None,
        mint_canonical_name_norm: str | None = None,
        mint_entity_type: str | None = None,
        borrowed_store: EntityStore | None = None,
        lookup_codes: Mapping[str, object] | None = None,
    ) -> LinkResult:
        """Link a row to a base entity or mint one, then add its data.

        Call ``configure_byod()`` first. Linking needs its ``"verified"`` mode and
        ``borrowed_store``. In ``"standalone"`` mode, only ``on_miss="mint"`` with
        ``link_keys`` empty or ``None`` works.

        Args:
            codes: Values to write. They are also the lookup inputs when
                ``lookup_codes`` is not given.
            canonical_name: Canonical name of a minted entity. A linked row
                ignores it and keeps the base entity's name.
            canonical_name_norm: Normalized canonical name.  Computed from
                ``canonical_name`` when ``None`` and a normalizer is available.
            entity_type: Entity type of a minted entity. A linked row ignores
                it and keeps the base entity's type.
            valid_from: ISO date from which a minted entity is valid. A linked row
                ignores it and keeps the base entity's dates.
            valid_until: ISO date from which a minted entity is no longer valid. A
                linked row ignores it.
            attrs: Attributes to set on the overlay entity.
            names: Additional name dicts to add (each with keys: name_kind,
                value, value_norm, and optionally lang, script, is_preferred).
            link_keys: Ordered list of systems to try for resolution.  If
                ``None`` or empty and ``on_miss="mint"``, the row is minted
                without linking.  If ``None`` or empty with any other
                ``on_miss``, all ``codes`` keys are tried.
            name_value_norm: Normalized canonical name used when ``"name"`` is
                in ``link_keys`` (the ``"name"`` strategy performs an exact
                normalized-name lookup on the borrowed store). A ``NameLinkKey``
                carries the current key, legacy key and original display text.
            valid_systems: Pre-computed ``frozenset`` of accepted code systems
                passed through to ``resolve_link`` (avoids a per-row
                ``SELECT DISTINCT``).
            on_miss: Behaviour when resolution fails.
                ``"skip"``: return the failure ``LinkResult`` unchanged.
                ``"error"``: raise ``ValueError``.
                ``"mint"``: create a new entity using ``mint_entity_id``.
            mint_entity_id: Entity ID or allocator used when a row mints.
            mint_canonical_name: Canonical name for a minted entity when
                ``canonical_name`` is ``None``.  A linked row ignores it.
            mint_canonical_name_norm: Normalized form of ``mint_canonical_name``.
            mint_entity_type: Entity type for a minted entity when
                ``entity_type`` is ``None``.  A linked row ignores it.
            borrowed_store: Live read-only store to link against. Linked rows
                keep its visible entity name and type. This builder does not
                close it.
            lookup_codes: Values for the declared lookup systems.
                On a mint they become codes unless overridden by ``codes``.

        Returns:
            LinkResult with the write action and lookup status. A mint has
            status ``"linked"`` and action ``"mint"``.

        Raises:
            RuntimeError: If the builder is not configured, or if the row needs
                linking and the builder or call cannot link.
            ValueError: If ``on_miss="error"`` and resolution fails.
        """
        mode = self._byod_write_mode
        if mode is None:
            raise RuntimeError("Call configure_byod() before link_and_add().")
        if not self._conn:
            raise RuntimeError("Database not created. Call create_database first.")

        base_store = borrowed_store if mode == "verified" else None
        result, write = self._plan_row(
            mode=mode,
            base_store=base_store,
            codes=codes,
            lookup_codes=lookup_codes,
            link_keys=link_keys,
            name_value_norm=name_value_norm,
            valid_systems=valid_systems,
            canonical_name=canonical_name,
            canonical_name_norm=canonical_name_norm,
            entity_type=entity_type,
            on_miss=on_miss,
            mint_entity_id=mint_entity_id,
            mint_canonical_name=mint_canonical_name,
            mint_canonical_name_norm=mint_canonical_name_norm,
            mint_entity_type=mint_entity_type,
            period=(valid_from, valid_until),
        )
        if write is not None:
            assert result.entity_id is not None
            if result.action == "link":
                valid_from = valid_until = None
            self._write_row(
                entity_id=result.entity_id,
                codes=write.codes,
                looked_up=write.looked_up,
                names=names,
                attrs=attrs,
                canonical_name=write.canonical_name,
                canonical_name_norm=write.canonical_name_norm,
                entity_type=write.entity_type,
                valid_from=valid_from,
                valid_until=valid_until,
                write_canonical=write.write_canonical,
            )
        return result

    def _plan_row(
        self,
        *,
        mode: ByodWriteMode,
        base_store: EntityStore | None,
        codes: dict[str, str],
        lookup_codes: Mapping[str, object] | None,
        link_keys: list[str] | None,
        name_value_norm: str | tuple[str, ...] | NameLinkKey | None,
        valid_systems: frozenset[str] | None,
        canonical_name: str | None,
        canonical_name_norm: str | None,
        entity_type: str | None,
        on_miss: Literal["mint", "skip", "error"],
        mint_entity_id: str | Callable[[], str] | None,
        mint_canonical_name: str | None,
        mint_canonical_name_norm: str | None,
        mint_entity_type: str | None,
        period: tuple[str | None, str | None],
    ) -> tuple[LinkResult, _RowWrite | None]:
        """Resolve the row and prepare its write without persisting anything."""
        verified = mode == "verified"
        # Pure-mint path: no base needed when link_keys is empty and on_miss=mint.
        pure_mint = on_miss == "mint" and not link_keys and not verified

        if not pure_mint and (base_store is None or self._linker is None):
            raise RuntimeError(
                "Linking needs configure_byod('verified', ...) and borrowed_store=."
            )

        from resolvekit._core.linking.linker import LinkResult

        if pure_mint:
            result: LinkResult = LinkResult.not_found("Pure-mint path: no link keys")
        else:
            link_codes = lookup_codes if lookup_codes is not None else codes
            result = cast(
                "LinkResult",
                self._linker.resolve_link(
                    link_codes,
                    list(link_keys) if link_keys else list(link_codes),
                    base_store,
                    valid_systems=valid_systems,
                    name_value_norm=name_value_norm,
                    normalize_code=self._normalizer.normalize_code,
                    period=period,
                ),
            )

        if result.is_success:
            entity_id = result.entity_id
            if entity_id is None:
                raise RuntimeError(
                    "Successful link result did not include an entity_id"
                )
            assert base_store is not None
            base_entity = base_store.get_entity(entity_id)
            if base_entity is None:
                raise ValueError(f"Linked entity {entity_id!r} is no longer visible")
            return replace(result, action="link"), _RowWrite(
                codes,
                {},
                base_entity.canonical_name,
                base_entity.canonical_name_norm,
                base_entity.entity_type,
                write_canonical=False,
            )

        if on_miss == "error":
            raise ValueError(
                f"Entity linking failed ({result.status}): {result.message}"
            )

        if on_miss == "mint" and result.status == "not_found":
            if mint_entity_id is None:
                raise ValueError("mint_entity_id must be provided when on_miss='mint'")

            if canonical_name is None:
                canonical_name = mint_canonical_name
                if canonical_name_norm is None:
                    canonical_name_norm = mint_canonical_name_norm
            if canonical_name is None:
                if verified:
                    return (
                        replace(
                            LinkResult.invalid_key("No usable label for minting"),
                            action="skip",
                        ),
                        None,
                    )
                raise RuntimeError("canonical_name is required for minting")

            if canonical_name_norm is None:
                canonical_name_norm = self._normalizer.normalize_name(canonical_name)

            if entity_type is None:
                entity_type = "custom" if mint_entity_type is None else mint_entity_type

            entity_id = (
                mint_entity_id if isinstance(mint_entity_id, str) else mint_entity_id()
            )
            return replace(LinkResult.linked(entity_id), action="mint"), _RowWrite(
                codes,
                looked_up_codes(
                    codes, lookup_codes, normalize=self._normalizer.normalize_code
                ),
                canonical_name,
                canonical_name_norm,
                entity_type,
                True,
            )

        return replace(result, action="skip"), None

    def commit(self) -> None:
        """Commit current transaction. Call periodically for large imports."""
        if self._conn:
            self._conn.commit()

    def close(self) -> None:
        """Close the database connection."""
        if self._conn:
            self._conn.commit()
            self._conn.close()
            self._conn = None

    def __enter__(self) -> BaseDataPackBuilder:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        if exc_type is None:
            self.commit()
        self.close()


def looked_up_codes(
    codes: dict[str, str],
    lookup_codes: Mapping[str, object] | None,
    *,
    normalize: Callable[[str, str], str],
) -> dict[str, str]:
    """Return the values that a new entity was looked up by and *codes* lack."""
    return {
        system: value
        for system, raw_value in (lookup_codes or {}).items()
        if system not in codes
        and (value := coerce_lookup_input(raw_value)) is not None
        and normalize(system, value)
    }


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()
