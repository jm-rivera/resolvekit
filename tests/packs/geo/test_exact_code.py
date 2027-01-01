import pytest

from resolvekit import AmbiguousResolutionError, Resolver
from resolvekit._core.model import ResolutionStatus


@pytest.fixture(scope="module")
def countries():
    with Resolver.lite() as resolver:
        yield resolver


class TestBareCodes:
    """Which codes are read when the call names no system."""

    def test_code_with_two_owners_is_ambiguous(self, countries):
        # The ISO code of the Netherlands Antilles until 2010, and the Olympic code of
        # Antigua and Barbuda.
        result = countries.resolve("ANT")
        assert result.status == ResolutionStatus.AMBIGUOUS
        assert {c.entity_id for c in result.candidates} == {
            "country/ANT",
            "country/ATG",
        }
        assert "from_system='ioccountrycode'" in repr(result)
        with pytest.raises(AmbiguousResolutionError) as error:
            countries.resolve_id("ANT")
        assert "'ioccountrycode'" in error.value.hint
        candidates = ["Antigua and Barbuda", "Netherlands Antilles"]
        assert countries.snap(query="ANT", candidates=candidates) is None
        assert countries.snap(query="ANT", candidates=candidates[:1]) == candidates[0]

    @pytest.mark.parametrize(
        ("text", "system", "entity_id"),
        [
            ("840", "iso_numeric", "country/USA"),
            ("076", "iso_numeric", "country/BRA"),
            ("76", "uicnumericalcountrycode", "country/NOR"),
            ("625", "gs1countrycode", "country/JOR"),
            ("ARS", "itulettercode", "country/SAU"),
            ("RC", "uicalphabeticalcountrycode", "country/CHN"),
        ],
    )
    def test_numbers_and_codes_of_radio_and_railways_need_a_system(
        self, countries, text, system, entity_id
    ):
        result = countries.resolve(text)
        assert result.entity_id is None
        (note,) = result.explain().applied_rules
        assert ("from_system=" if text.isdecimal() else system) in note
        assert countries.resolve_id(text, from_system=system) == entity_id

    def test_a_number_that_the_caller_added_needs_none(self, countries):
        rows = [{"name": "France", "no": "8888"}]
        with countries.augment(
            rows, link_on=["name"], add_codes={"iso_numeric": "no"}
        ) as own:
            assert own.resolve_id("8888") == "country/FRA"
            assert own.resolve_id("840") is None

    @pytest.mark.parametrize("code", ["BUR", "SUN"])
    def test_a_former_code_that_the_caller_added_is_read_as_theirs(
        self, countries, code
    ):
        rows = [{"name": "France", "code": code}]
        with countries.augment(
            rows, link_on=["name"], add_codes={"iso3": "code"}
        ) as own:
            found = {c.entity_id for c in own.resolve(code).candidates}
            assert "country/FRA" in found
            assert "country/BFA" not in found

    @pytest.mark.parametrize(
        ("text", "entity_id"),
        [
            ("GB", "country/GBR"),
            ("GER", "country/DEU"),
            ("NIG", "country/NER"),  # Nigeria for radio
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
        assert countries.snap(query=text, candidates=[entity_id]) is None
        assert countries.resolve_id(text, from_system="fips104") == entity_id

    def test_integers_without_their_zeros_never_give_another_country(self, countries):
        codes = [4, 20, 76, 840]
        expected = ["AFG", "AND", "BRA", "USA"]
        for policy in ("null", "best"):
            found = countries.bulk(values=codes, to="iso3", on_ambiguous=policy)
            assert found == [None] * 4
        assert (
            countries.bulk(values=codes, to="iso3", from_system="iso_numeric")
            == expected
        )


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
