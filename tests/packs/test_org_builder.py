"""Tests for OrgDataPackBuilder."""

import json
import sqlite3

import pytest


def _link_to_base(builder, base_dir):
    from resolvekit.core.sqlite_snapshot import SQLiteSnapshot
    from resolvekit.packs.org.normalizer import OrgNormalizer

    builder.configure_byod(
        "legacy",
        normalizer=OrgNormalizer(),
        base_snapshots=[SQLiteSnapshot.capture(base_dir / "entities.sqlite")],
    )


class TestOrgDataPackBuilderInit:
    def test_init_creates_output_directory(self, tmp_path):
        from resolvekit.packs.org.build.builder import OrgDataPackBuilder

        output_dir = tmp_path / "new_dir"
        _builder = OrgDataPackBuilder(output_dir=output_dir)

        assert output_dir.exists()

    def test_inherits_base_functionality(self, tmp_path):
        from resolvekit.packs.org.build.builder import OrgDataPackBuilder
        from resolvekit.shared import BaseDataPackBuilder

        builder = OrgDataPackBuilder(output_dir=tmp_path)

        assert isinstance(builder, BaseDataPackBuilder)


class TestBuildMetadataOverride:
    def test_build_metadata_uses_org_defaults(self, tmp_path):
        from resolvekit.packs.org.build.builder import OrgDataPackBuilder

        builder = OrgDataPackBuilder(output_dir=tmp_path)
        metadata = builder.build_metadata(
            datapack_id="org_test_v1",
            source_datasets=["test_data"],
        )

        assert metadata["datapack_id"] == "org_test_v1"
        assert metadata["domain_pack_id"] == "org"
        assert metadata["feature_schema_version"] == "org.features.v1"

        metadata_path = tmp_path / "metadata.json"
        assert metadata_path.exists()

        with open(metadata_path) as f:
            written = json.load(f)
        assert written["domain_pack_id"] == "org"


class TestOrgOverlayMetadata:
    def test_builds_overlay_metadata_with_org_defaults(self, tmp_path):
        from resolvekit.packs.org.build.builder import OrgDataPackBuilder

        builder = OrgDataPackBuilder(output_dir=tmp_path)
        metadata = builder.build_overlay_metadata(
            datapack_id="org_overlay_v1",
            base_module_ids=["org.companies"],
            source_datasets=["custom_data"],
            link_keys=["lei"],
        )

        assert metadata["datapack_id"] == "org_overlay_v1"
        assert metadata["domain_pack_id"] == "org"
        assert metadata["feature_schema_version"] == "org.features.v1"
        assert metadata["pack_type"] == "overlay"
        assert metadata["base_module_ids"] == ["org.companies"]
        assert metadata["link_keys"] == ["lei"]
        assert metadata["allow_new_entities"] is False

    def test_overlay_metadata_rejects_empty_base_id(self, tmp_path):
        from resolvekit.packs.org.build.builder import OrgDataPackBuilder

        builder = OrgDataPackBuilder(output_dir=tmp_path)

        with pytest.raises(ValueError, match="base_module_ids must not be empty"):
            builder.build_overlay_metadata(
                datapack_id="org_overlay_v1",
                base_module_ids=[],
                source_datasets=["custom_data"],
                link_keys=["lei"],
            )


class TestOrgLinkAndAdd:
    def _create_base_module(self, base_dir):
        from resolvekit.packs.org.build.builder import OrgDataPackBuilder

        base_dir.mkdir(parents=True, exist_ok=True)
        with OrgDataPackBuilder(output_dir=base_dir) as builder:
            builder.create_database()
            builder.add_entity(
                entity_id="org/apple",
                entity_type="org.company",
                canonical_name="Apple Inc.",
                canonical_name_norm="apple",
            )
            builder.add_code(
                entity_id="org/apple",
                system="lei",
                value="HWUPKR0MPOU8FGXBT394",
                value_norm="hwupkr0mpou8fgxbt394",
            )
            builder.add_entity(
                entity_id="org/msft",
                entity_type="org.company",
                canonical_name="Microsoft Corporation",
                canonical_name_norm="microsoft",
            )
            builder.add_code(
                entity_id="org/msft",
                system="lei",
                value="INR2EJN1ERAN0W5ZP974",
                value_norm="inr2ejn1eran0w5zp974",
            )
            builder.finalize()

    def test_link_and_add_end_to_end(self, tmp_path):
        from resolvekit.packs.org.build.builder import OrgDataPackBuilder

        base_dir = tmp_path / "base"
        self._create_base_module(base_dir)

        overlay_dir = tmp_path / "overlay"
        with OrgDataPackBuilder(output_dir=overlay_dir) as builder:
            builder.create_database()
            _link_to_base(builder, base_dir)

            result = builder.link_and_add(
                codes={"lei": "HWUPKR0MPOU8FGXBT394"},
                attrs={"revenue_usd": 394000000000},
            )

            builder.finalize()
            builder.build_overlay_metadata(
                datapack_id="org_enrichment_v1",
                base_module_ids=["org.companies"],
                source_datasets=["financials"],
                link_keys=["lei"],
            )

        assert result.is_success
        assert result.entity_id == "org/apple"

        conn = sqlite3.connect(overlay_dir / "entities.sqlite")
        row = conn.execute(
            "SELECT canonical_name, attrs_json FROM entities WHERE entity_id = ?",
            ("org/apple",),
        ).fetchone()
        conn.close()

        assert row is not None
        assert row[0] == "Apple Inc."  # Fetched from base
        assert json.loads(row[1])["revenue_usd"] == 394000000000

    def test_link_and_add_not_found(self, tmp_path):
        from resolvekit.packs.org.build.builder import OrgDataPackBuilder

        base_dir = tmp_path / "base"
        self._create_base_module(base_dir)

        overlay_dir = tmp_path / "overlay"
        with OrgDataPackBuilder(output_dir=overlay_dir) as builder:
            builder.create_database()
            _link_to_base(builder, base_dir)

            result = builder.link_and_add(
                codes={"lei": "NONEXISTENT0000000000"},
                canonical_name="Unknown Corp",
                entity_type="org.company",
            )

        assert not result.is_success
        assert result.status == "not_found"
