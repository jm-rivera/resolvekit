"""Tests for GeoNormalizer."""

from resolvekit._core.linking import Normalizer


class TestGeoNormalizer:
    def test_satisfies_normalizer_protocol(self):
        from resolvekit._packs.geo.normalizer import GeoNormalizer

        normalizer = GeoNormalizer()
        assert isinstance(normalizer, Normalizer)

    def test_normalize_name_lowercases(self):
        from resolvekit._packs.geo.normalizer import GeoNormalizer

        normalizer = GeoNormalizer()
        assert normalizer.normalize_name("FRANCE") == "france"
        assert normalizer.normalize_name("Germany") == "germany"

    def test_normalize_name_preserves_diacritics(self):
        from resolvekit._packs.geo.normalizer import GeoNormalizer

        normalizer = GeoNormalizer()
        assert normalizer.normalize_name("São Paulo") == "são paulo"
        assert normalizer.normalize_name("Côte d'Ivoire") == "côte d'ivoire"
        assert normalizer.normalize_name("München") == "münchen"

    def test_normalize_name_collapses_whitespace(self):
        from resolvekit._packs.geo.normalizer import GeoNormalizer

        normalizer = GeoNormalizer()
        assert normalizer.normalize_name("United   States") == "united states"
        assert normalizer.normalize_name("  France  ") == "france"

    def test_normalize_name_applies_nfkc(self):
        from resolvekit._packs.geo.normalizer import GeoNormalizer

        normalizer = GeoNormalizer()
        # NFKC splits the ligature U+FB01 into "fi".
        assert normalizer.normalize_name("ﬁnland") == "finland"

    def test_normalize_code_iso3_casefolds(self):
        """The builder stores codes in lowercase."""
        from resolvekit._packs.geo.normalizer import GeoNormalizer

        normalizer = GeoNormalizer()
        assert normalizer.normalize_code("iso3", "FRA") == "fra"
        assert normalizer.normalize_code("iso3", "Deu") == "deu"

    def test_normalize_code_iso2_casefolds(self):
        """The builder stores codes in lowercase."""
        from resolvekit._packs.geo.normalizer import GeoNormalizer

        normalizer = GeoNormalizer()
        assert normalizer.normalize_code("iso2", "FR") == "fr"
        assert normalizer.normalize_code("iso2", "De") == "de"

    def test_normalize_code_dcid_casefolds(self):
        """The builder stores codes in lowercase."""
        from resolvekit._packs.geo.normalizer import GeoNormalizer

        normalizer = GeoNormalizer()
        assert normalizer.normalize_code("dcid", "geo/FRA") == "geo/fra"
        assert normalizer.normalize_code("dcid", "geo/Country") == "geo/country"

    def test_normalize_code_geonameid_strips_whitespace(self):
        from resolvekit._packs.geo.normalizer import GeoNormalizer

        normalizer = GeoNormalizer()
        assert normalizer.normalize_code("geonameid", " 3017382 ") == "3017382"

    def test_normalize_code_unknown_system_strips_whitespace(self):
        from resolvekit._packs.geo.normalizer import GeoNormalizer

        normalizer = GeoNormalizer()
        assert normalizer.normalize_code("other", " value ") == "value"
