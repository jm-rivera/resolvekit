"""``result.refinements()`` gives contexts that select one candidate."""

import json
import warnings

import pytest

from resolvekit import Resolver
from resolvekit.core.errors import ResolutionError
from resolvekit.core.model import ResolutionResult

SERIES = [
    {"id": "f", "name": "Enrolment", "sex": "Female", "unit": "%"},
    {"id": "m", "name": "Enrolment", "sex": "Male", "unit": "%"},
    {"id": "t", "name": "Enrolment", "sex": "Total", "unit": "%", "note": "revised"},
]


@pytest.fixture(scope="module")
def resolver():
    with Resolver.auto() as shared:
        yield shared


@pytest.fixture
def series():
    with Resolver.from_records(
        SERIES, name="name", id="id", attrs="rest", domain="series"
    ) as own:
        yield own


def test_each_context_selects_its_candidate(resolver):
    names = sorted({name for name, _ in resolver.names()})
    tied = [
        (name, result)
        for name, result in zip(
            names, resolver.bulk(values=names, to=None), strict=True
        )
        if result.is_ambiguous
    ]
    settled = 0
    # A context that nothing loaded can match warns.
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        for name, result in tied[::4]:
            for entity_id, context in result.refinements().items():
                assert resolver.resolve(name, context=context).entity_id == entity_id
                settled += 1
    assert settled > len(tied[::4])


def test_a_country_settles_a_tie_between_countries(resolver):
    assert {
        entity_id: context.country
        for entity_id, context in resolver.resolve("Congo").refinements().items()
    } == {"country/COD": "CD", "country/COG": "CG"}


def test_own_records_are_told_apart_by_their_attributes(series):
    # Every record has the unit, and only one has a note.
    assert {
        entity_id: context.attributes
        for entity_id, context in series.resolve("Enrolment").refinements().items()
    } == {
        "series/f": {"sex": "Female"},
        "series/m": {"sex": "Male"},
        "series/t": {"sex": "Total"},
    }


def test_the_context_and_domain_of_the_call_are_kept(resolver):
    context = {"entity_types": {"geo.country"}, "as_of": "2020-01-01"}
    result = resolver.resolve("Congo", domain="geo", context=context)
    found = result.refinements()
    assert set(found) == {"country/COD", "country/COG"}
    for refined in found.values():
        assert refined.entity_types == {"geo.country"}
        assert refined.as_of is not None


def test_a_settled_result_has_none(resolver):
    assert resolver.resolve("France").refinements() == {}
    assert resolver.resolve("Atlantis Prime").refinements() == {}


def test_a_result_without_its_resolver_raises(series):
    result = series.resolve("Enrolment")
    loaded = ResolutionResult.model_validate(json.loads(result.model_dump_json()))
    with pytest.raises(ResolutionError):
        loaded.refinements()
    series.close()
    with pytest.raises(ResolutionError):
        result.refinements()


def test_the_old_name_names_the_new_one(resolver):
    with pytest.raises(AttributeError, match=r"refinements\(\)"):
        _ = resolver.resolve("Congo").refinement_hints
