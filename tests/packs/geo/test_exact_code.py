import pytest

from resolvekit import AmbiguousResolutionError, Resolver
from resolvekit._core.model import ResolutionStatus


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
            ("GB", "country/GBR"),
            ("GER", "country/DEU"),  # one owner
        ],
    )
    def test_iso_form_or_single_owner_resolves(self, countries, text, entity_id):
        assert countries.resolve_id(text) == entity_id

    @pytest.mark.parametrize(
        ("text", "entity_id"), [("SW", "country/SWE"), ("NT", "country/ANT")]
    )
    def test_fips_code_matches_only_when_asked(self, countries, text, entity_id):
        assert countries.resolve_id(text) is None
        assert countries.bulk([text], to="iso3") == [None]
        assert countries.parse(f"From {text} to Kenya").entities[0].surface == "Kenya"
        assert countries.snap(query=text, candidates=[entity_id]) is None
        assert countries.resolve_id(text, from_system="fips104") == entity_id

    def test_integers_without_their_zeros_never_give_another_country(self, countries):
        codes = [4, 20, 76, 840]
        expected = ["AFG", "AND", "BRA", "USA"]
        assert countries.bulk(values=codes, to="iso3", on_ambiguous="null") == [
            "AFG",
            None,
            None,
            "USA",
        ]
        assert (
            countries.bulk(values=codes, to="iso3", from_system="iso_numeric")
            == expected
        )

    @pytest.mark.parametrize("candidates", [["Brazil", "Norway"], ["Norway"]])
    def test_snap_picks_only_a_sole_owner(self, countries, candidates):
        expected = "Norway" if len(candidates) == 1 else None
        assert countries.snap(query="76", candidates=candidates) == expected

    def test_hints_name_the_system_that_settles_it(self, countries):
        assert "from_system='iso_numeric'" in repr(countries.resolve("76"))
        with pytest.raises(AmbiguousResolutionError) as error:
            countries.resolve_id("76")
        assert "'iso_numeric'" in error.value.hint

    def test_no_system_is_named_when_both_owners_share_it(self, countries):
        assert "from_system" not in repr(countries.resolve("61"))


def test_no_system_is_named_for_a_rival_found_by_name():
    records = [
        {"id": "a", "name": "Alpha", "erp": "KX7", "crm": "KX7", "al": None},
        {"id": "b", "name": "Beta", "erp": None, "crm": None, "al": "KX7"},
    ]
    with Resolver.from_records(
        records, name="name", id="id", codes=["erp", "crm"], aliases="al"
    ) as resolver:
        result = resolver.resolve("KX7")
        assert result.is_ambiguous
        assert "from_system" not in repr(result)
