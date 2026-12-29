"""``result.refinements()`` gives contexts that select one candidate."""

import json
import warnings

import pytest

from resolvekit import Resolver
from resolvekit.capabilities import DefaultMatching, Match, Matcher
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
    # Every record has the unit, and a note on one record says nothing of the others.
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


def test_a_parent_whose_members_are_unknown_is_passed_over(resolver):
    # One candidate belongs to a UN list that does not go back to this date.
    result = resolver.resolve("Voluntary non-core", context={"as_of": "2020-01-01"})
    assert result.is_ambiguous
    assert result.refinements()


@pytest.mark.parametrize(
    ("evidence", "text", "rules"),
    [
        # The first call does not ask the matcher.
        ("inexact", "rate", {"min_tier": "fts"}),
        # The preference of the first call chose among the matcher's answers.
        ("exact", "Zebra", {"prefer_types": "s.one"}),
    ],
)
def test_contexts_hold_without_the_rules_of_the_first_call(evidence, text, rules):
    rows = [
        {"id": "a", "name": "Enrolment rate", "type": "s.one", "unit": "%"},
        {"id": "b", "name": "Enrolment rate", "type": "s.two", "unit": "%"},
        {"id": "d", "name": "Zebra", "type": "s.one", "unit": "kg"},
    ]
    answer = (
        Match(id="s/d", score=0.99)
        if evidence == "inexact"
        else Match(name="Enrolment rate")
    )
    matcher = Matcher(
        "m",
        lambda questions: [[answer] for _ in questions],
        evidence=evidence,
        accept_from=0.5 if evidence == "inexact" else None,
    )
    with Resolver.from_records(
        rows,
        name="name",
        id="id",
        attrs=["unit"],
        entity_type="type",
        domain="s",
        capabilities=[DefaultMatching(), matcher],
        cache=False,
    ) as own:
        result = own.resolve(text, **rules)
        assert result.is_ambiguous
        for entity_id, context in result.refinements().items():
            assert own.resolve(text, context=context).entity_id == entity_id


def test_a_shared_code_names_the_system_of_each_owner():
    rows = [
        {"id": "a", "name": "Aster", "x": "11", "y": "22"},
        {"id": "b", "name": "Birch", "x": "22", "y": "33"},
    ]
    with Resolver.from_records(
        rows, name="name", id="id", codes=["x", "y"], domain="s", cache=False
    ) as own:
        tied = own.resolve("22")
        assert "from_system='y' selects s/a" in repr(tied)
        assert "from_system='x' selects s/b" in repr(tied)
        assert own.resolve("22", from_system="y").entity_id == "s/a"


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
