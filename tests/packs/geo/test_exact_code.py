import pytest

from resolvekit import Resolver
from resolvekit.core.model import ResolutionStatus
from resolvekit.packs.geo.sources import GeoExactCodeSource


@pytest.fixture(scope="module")
def countries():
    with Resolver.lite() as resolver:
        yield resolver


class TestSharedCodes:
    """A bare code that several countries own does not pick one of them."""

    @pytest.mark.parametrize(
        ("text", "owners"),
        [
            ("76", {"country/BRA", "country/NOR"}),  # ISO numeric, UIC
            ("61", {"country/AUS", "country/KOR"}),  # both UIC
            ("NIG", {"country/NER", "country/NGA"}),  # IOC, ITU
        ],
    )
    def test_code_with_two_owners_is_ambiguous(self, countries, text, owners):
        result = countries.resolve(text)
        assert result.status == ResolutionStatus.AMBIGUOUS
        assert {c.entity_id for c in result.candidates} == owners

    @pytest.mark.parametrize(
        ("text", "entity_id"),
        [
            ("076", "country/BRA"),  # standard form of ISO numeric
            ("840", "country/USA"),
            ("GB", "country/GBR"),  # GB is Gabon in FIPS
            ("GER", "country/DEU"),  # one owner
        ],
    )
    def test_iso_form_or_single_owner_resolves(self, countries, text, entity_id):
        assert countries.resolve_id(text) == entity_id

    def test_integers_without_their_zeros_never_give_another_country(self, countries):
        codes = [4, 20, 76, 840]
        expected = ["AFG", "AND", "BRA", "USA"]
        assert countries.bulk(values=codes, to="iso3") == ["AFG", None, None, "USA"]
        assert (
            countries.bulk(values=codes, to="iso3", from_system="iso_numeric")
            == expected
        )

    def test_repr_names_the_system_that_settles_it(self, countries):
        assert "from_system='iso_numeric'" in repr(countries.resolve("76"))


class TestGeoExactCodeSourceName:
    def test_source_name_endswith_exact_code(self):
        """decision.py and extractor.py rely on endswith('exact_code')."""
        source = GeoExactCodeSource()
        assert source.name.endswith("exact_code")

    def test_source_name_contains_exact_code(self):
        """runner.py uses 'exact_code' in source_name."""
        source = GeoExactCodeSource()
        assert "exact_code" in source.name
