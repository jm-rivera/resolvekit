"""Which short texts are read as the code of a place.

"us", "a" and "na" are also words or marks of a missing value, so they match only if
the call asks for a country, and "na" never does.
"""

import pytest

from resolvekit._core.model import ResolutionContext
from resolvekit._packs.geo import GeoPack
from tests.conftest import MockEntityStore, make_query, single_pack_runner

_COUNTRY = ResolutionContext(entity_types=frozenset({"geo.country"}))

_CODES = {
    ("iso2", "us"): ["country/USA"],
    ("itulettercode", "us"): ["country/USA"],
    ("iso2", "in"): ["country/IND"],
    ("iso2", "na"): ["country/NAM"],
    ("iso3", "gbr"): ["country/GBR"],
    ("iso_numeric", "840"): ["country/USA"],
    ("dcid", "country/usa"): ["country/USA"],
    ("wikidata", "q30"): ["country/USA"],
    ("ioccountrycode", "ger"): ["country/DEU"],
    ("uicalphabeticalcountrycode", "a"): ["country/AUT"],
}


@pytest.fixture(scope="module")
def runner():
    return single_pack_runner(store=MockEntityStore(codes=_CODES), pack=GeoPack())


@pytest.mark.parametrize(
    ("text", "expected", "system"),
    [
        ("US", "country/USA", "iso2"),
        ("IN", "country/IND", "iso2"),
        ("GBR", "country/GBR", "iso3"),
        ("GER", "country/DEU", "ioccountrycode"),
        ("840", "country/USA", "iso_numeric"),
        ("country/USA", "country/USA", "dcid"),
        ("wikidata:Q30", "country/USA", "wikidata"),
        ("Q30", "country/USA", "wikidata"),
    ],
)
def test_codes_match(runner, text, expected, system):
    result = runner.resolve(make_query(text), ResolutionContext())
    assert result.entity_id == expected
    (evidence,) = result.candidates[0].top_evidence
    assert evidence.matched_field == f"code.{system}"


@pytest.mark.parametrize("context", [ResolutionContext(), _COUNTRY])
@pytest.mark.parametrize("text", ["NA", "Na", "na", "a"])
def test_marks_of_a_missing_value_and_small_letters_never_match(runner, text, context):
    assert runner.resolve(make_query(text), context).entity_id is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("us", "country/USA"),
        ("Us", "country/USA"),
        ("in", "country/IND"),
        ("gbr", "country/GBR"),
        ("A", "country/AUT"),
    ],
)
def test_short_words_match_only_for_a_call_that_asks_for_a_country(
    runner, text, expected
):
    query = make_query(text)
    assert runner.resolve(query, ResolutionContext()).entity_id is None
    organization = ResolutionContext(entity_types=frozenset({"org.company"}))
    assert runner.resolve(query, organization).entity_id is None
    assert runner.resolve(query, _COUNTRY).entity_id == expected
