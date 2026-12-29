from resolvekit.packs.geo.sources import GeoExactCodeSource


class TestGeoExactCodeSourceName:
    def test_source_name_endswith_exact_code(self):
        source = GeoExactCodeSource()
        assert source.name.endswith("exact_code")

    def test_source_name_contains_exact_code(self):
        source = GeoExactCodeSource()
        assert "exact_code" in source.name
