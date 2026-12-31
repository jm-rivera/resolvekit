"""What resolve() does with a text that is close to several names, or to one."""

import pytest

from resolvekit import ResolutionStatus, Resolver
from resolvekit.capabilities import FullTextSearch


@pytest.fixture(scope="module")
def resolver():
    with Resolver.auto() as opened:
        yield opened


@pytest.mark.parametrize(
    ("text", "entity_id"),
    [
        # "netherland" and "australi" are words of longer stored names.
        ("Netherland", "country/NLD"),
        ("Australi", "country/AUS"),
        ("World Bank Nairobi", "undata-geo/G00700300"),
    ],
)
def test_a_miss_lists_the_entity_with_the_closest_name(resolver, text, entity_id):
    result = resolver.resolve(text)
    assert result.status is ResolutionStatus.NO_MATCH
    assert entity_id in [candidate.entity_id for candidate in result.candidates]


@pytest.mark.parametrize("domain", ["org", "custom"])
def test_a_name_with_a_town_lists_the_record(domain):
    with Resolver.from_records(
        [{"name": "Kibera School"}, {"name": "Jinja Clinic"}],
        name="name",
        domain=domain,
        cache=False,
    ) as own:
        result = own.resolve("Kibera School, Nairobi")
    assert result.status is ResolutionStatus.NO_MATCH
    assert result.candidates[0].entity_id == f"{domain}/0"


def test_text_search_alone_does_not_choose_between_owners_of_a_name():
    with Resolver.auto(capabilities=[FullTextSearch()]) as resolver:
        result = resolver.resolve("Congo")
        assert result.is_ambiguous
        assert {"country/COD", "country/COG"} == {
            candidate.entity_id for candidate in result.candidates
        }
        assert resolver.resolve_id("Kenya") == "country/KEN"


@pytest.mark.parametrize(
    ("text", "entity_id"),
    [
        ("Hope Communiy Initiative", "custom/0"),
        ("St. Paul's Hospital Arau", "custom/2"),
        ("Escuela 1o de Mayo", "custom/9"),
        # Two wrong letters, a word of neither name, a word of another name, or a label.
        ("St. Paul's Hospital Arusha", None),
        ("Hope Youth Initiative", None),
        ("Red Skirt Small", None),
        ("Phase 1b", None),
    ],
)
def test_one_wrong_letter_tells_similar_records_apart(text, entity_id):
    names = [
        "Hope Community Initiative",
        "Hope Women Initiative",
        "St. Paul's Hospital Arua",
        "St. Paul's Hospital Jinja",
        "Red Shirt Small",
        "Red Shirt Large",
        "Blue Skirt Small",
        "Phase 1a",
        "Phase 2a",
        "Escuela 1º de Mayo",
    ]
    with Resolver.from_records(
        [{"name": name} for name in names], name="name", cache=False
    ) as own:
        assert own.resolve(text).entity_id == entity_id
