"""Tests for build_byod_pack: standalone builds mint every row."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def _entity_ids(pack_dir: Path) -> set[str]:
    conn = sqlite3.connect(pack_dir / "entities.sqlite")
    rows = conn.execute("SELECT entity_id FROM entities").fetchall()
    conn.close()
    return {r[0] for r in rows}


class TestMintedEntities:
    def test_pure_mint_from_records_all_rows_minted(self, tmp_path: Path) -> None:
        from resolvekit._core.byod.build import build_byod_pack
        from resolvekit._core.byod.intake import RecordSchema

        rows = [
            {"id": "w1", "label": "Widget"},
            {"id": "w2", "label": "Gadget"},
        ]
        schema = RecordSchema.resolve(rows, name="label", id="id")

        outcome = build_byod_pack(
            records=rows,
            schema=schema,
            domain="custom",
            namespace="my_items",
            pack_type="base",
            link_on=[],
            on_miss="mint",
            cache=False,
        )

        assert outcome.minted == 2
        assert outcome.linked == 0
        ids = _entity_ids(outcome.pack_dir)
        assert "my_items/w1" in ids
        assert "my_items/w2" in ids

    def test_minted_entities_use_namespace_prefix(self, tmp_path: Path) -> None:
        from resolvekit._core.byod.build import build_byod_pack
        from resolvekit._core.byod.intake import RecordSchema

        rows = [
            {"id": "r1", "name": "Alpha"},
            {"id": "r2", "name": "Beta"},
        ]
        schema = RecordSchema.resolve(rows, name="name", id="id")

        outcome = build_byod_pack(
            records=rows,
            schema=schema,
            domain="custom",
            namespace="ns",
            pack_type="base",
            link_on=[],
            on_miss="mint",
            cache=False,
        )

        ids = _entity_ids(outcome.pack_dir)
        assert "ns/r1" in ids
        assert "ns/r2" in ids

    def test_two_minted_rows_same_name_are_distinct_entities(
        self, tmp_path: Path
    ) -> None:
        from resolvekit._core.byod.build import build_byod_pack
        from resolvekit._core.byod.intake import RecordSchema

        rows = [
            {"id": "a", "name": "Duplicate"},
            {"id": "b", "name": "Duplicate"},
        ]
        schema = RecordSchema.resolve(rows, name="name", id="id")

        outcome = build_byod_pack(
            records=rows,
            schema=schema,
            domain="custom",
            namespace="ns",
            pack_type="base",
            link_on=[],
            on_miss="mint",
            cache=False,
        )

        assert outcome.minted == 2
        ids = _entity_ids(outcome.pack_dir)
        assert "ns/a" in ids
        assert "ns/b" in ids
