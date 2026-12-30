"""Contract tests for the normalizer-version gate and code-normalization surface.

Covers four contract points:

(a) GeoNormalizer and OrgNormalizer casefold all code systems.
(b) DataPackLoader.load raises DataPackNormalizerVersionError for packs
    whose metadata omits or mismatches normalizer_version.
(c) Resolver._runner.normalize_code_value routes through the domain's
    normalizer (GeoNormalizer for geo, OrgNormalizer for org).
(d) resolve("FRA", from_system="iso3") on Resolver.lite() resolves the same
    entity as entity("FRA", from_system="iso3"), in either case.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from resolvekit._core.datapack import NORMALIZER_VERSION, DataPackLoader
from resolvekit._core.errors import DataPackNormalizerVersionError


def _write_sqlite(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE entities (entity_id TEXT PRIMARY KEY)")
    conn.close()


def _base_metadata(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "datapack_id": "geo.countries-v1",
        "module_id": "geo.countries",
        "domain_pack_id": "geo",
        "entity_schema_version": "1.0",
        "feature_schema_version": "geo.features.v1",
        "normalizer_version": NORMALIZER_VERSION,
        "build_timestamp": "2024-01-15T10:00:00Z",
    }
    payload.update(overrides)
    return payload


class TestNormalizerCasefolds:
    def test_geo_iso3_casefolds(self) -> None:
        from resolvekit._packs.geo.normalizer import GeoNormalizer

        assert GeoNormalizer().normalize_code("iso3", "FRA") == "fra"

    def test_geo_iso2_casefolds(self) -> None:
        from resolvekit._packs.geo.normalizer import GeoNormalizer

        assert GeoNormalizer().normalize_code("iso2", "US") == "us"

    def test_org_duns_strips_dashes(self) -> None:
        from resolvekit._packs.org.normalizer import OrgNormalizer

        assert OrgNormalizer().normalize_code("duns", "12-345-6789") == "123456789"

    def test_org_lei_casefolds(self) -> None:
        from resolvekit._packs.org.normalizer import OrgNormalizer

        assert OrgNormalizer().normalize_code("lei", "ABC") == "abc"


class TestNormalizerVersionGate:
    def test_raises_when_normalizer_version_absent(self, tmp_path: Path) -> None:
        """Absent normalizer_version defaults to 'legacy', which the gate rejects."""
        meta = _base_metadata()
        del meta["normalizer_version"]  # type: ignore[misc]
        (tmp_path / "metadata.json").write_text(json.dumps(meta))
        _write_sqlite(tmp_path / "entities.sqlite")

        with pytest.raises(DataPackNormalizerVersionError):
            DataPackLoader().load(tmp_path)

    def test_raises_when_normalizer_version_is_legacy(self, tmp_path: Path) -> None:
        """'legacy' is the sentinel for packs written without a normalizer_version."""
        meta = _base_metadata(normalizer_version="legacy")
        (tmp_path / "metadata.json").write_text(json.dumps(meta))
        _write_sqlite(tmp_path / "entities.sqlite")

        with pytest.raises(DataPackNormalizerVersionError) as exc_info:
            DataPackLoader().load(tmp_path)

        err = exc_info.value
        assert err.expected == NORMALIZER_VERSION
        assert err.found == "legacy"

    def test_raises_when_normalizer_version_mismatches(self, tmp_path: Path) -> None:
        """A hypothetical future version also triggers the gate."""
        meta = _base_metadata(normalizer_version="casefold.2")
        (tmp_path / "metadata.json").write_text(json.dumps(meta))
        _write_sqlite(tmp_path / "entities.sqlite")

        with pytest.raises(DataPackNormalizerVersionError) as exc_info:
            DataPackLoader().load(tmp_path)

        assert exc_info.value.found == "casefold.2"

    def test_passes_with_correct_normalizer_version(self, tmp_path: Path) -> None:
        (tmp_path / "metadata.json").write_text(json.dumps(_base_metadata()))
        _write_sqlite(tmp_path / "entities.sqlite")

        pack = DataPackLoader().load(tmp_path)
        assert pack.metadata.normalizer_version == NORMALIZER_VERSION


class TestNormalizeCodeValueAccessor:
    @pytest.fixture(scope="class")
    def lite_resolver(self):
        from resolvekit._core.api.resolver import Resolver

        return Resolver.lite()

    def test_geo_iso3_casefolds_via_runner(self, lite_resolver) -> None:
        result = lite_resolver._runner.normalize_code_value("iso3", "FRA")
        assert result == "fra"

    def test_geo_iso3_idempotent_on_lowercase(self, lite_resolver) -> None:
        result = lite_resolver._runner.normalize_code_value("iso3", "fra")
        assert result == "fra"

    def test_org_duns_strips_dashes_via_runner(self) -> None:
        from resolvekit._core.api.resolver import Resolver

        with Resolver.from_records(
            [{"label": "Acme", "duns": "123456789"}],
            domain="org",
            name="label",
            codes=["duns"],
            cache=False,
            warm=False,
        ) as resolver:
            result = resolver._runner.normalize_code_value("duns", "12-345-6789")
        assert result == "123456789"

    def test_accepts_pack_filter_kwarg(self, lite_resolver) -> None:
        result = lite_resolver._runner.normalize_code_value(
            "iso3", "FRA", pack_filter=frozenset({"geo"})
        )
        assert result == "fra"


class TestResolveParity:
    """resolve("FRA", from_system="iso3") resolves the same entity as entity()."""

    @pytest.fixture(scope="class")
    def lite_resolver(self):
        from resolvekit._core.api.resolver import Resolver

        return Resolver.lite()

    @pytest.mark.parametrize(
        ("code", "system", "entity_id"),
        [
            ("FRA", "iso3", "country/FRA"),
            ("ZZZ", "iso3", None),
            (4, "iso_numeric", "country/AFG"),
            (840.0, "iso_numeric", "country/USA"),
            (None, "iso3", None),
            ("", "iso3", None),
        ],
    )
    def test_resolve_from_system_matches_entity_lookup(
        self, lite_resolver, code, system, entity_id
    ) -> None:
        entity = lite_resolver.entity(code, from_system=system)
        result = lite_resolver.resolve(code, from_system=system)

        assert result.entity_id == entity_id
        assert (entity and entity.entity_id) == entity_id

    def test_entity_of_nothing_is_none(self, lite_resolver) -> None:
        for text in (None, "", " "):
            assert lite_resolver.entity(text) is None
        with pytest.raises(TypeError):
            lite_resolver.entity(True, from_system="iso_numeric")

    def test_resolve_from_system_lowercase_matches(self, lite_resolver) -> None:
        via_upper = lite_resolver.resolve("FRA", from_system="iso3")
        via_lower = lite_resolver.resolve("fra", from_system="iso3")

        assert via_upper.entity_id is not None
        assert via_lower.entity_id is not None
        assert via_upper.entity_id == via_lower.entity_id

    def test_entity_lookup_case_insensitive(self, lite_resolver) -> None:
        via_upper = lite_resolver.entity("FRA", from_system="iso3")
        via_lower = lite_resolver.entity("fra", from_system="iso3")

        assert via_upper is not None
        assert via_lower is not None
        assert via_upper.entity_id == via_lower.entity_id
