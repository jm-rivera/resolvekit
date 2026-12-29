"""The context on the caller's own records, alone and beside the countries."""

from collections.abc import Iterator
from decimal import Decimal
from importlib.resources import files
from pathlib import Path

import numpy as np
import pytest

from resolvekit import ResolutionContext, Resolver
from resolvekit.errors import UnknownContextKeyError

_COUNTRIES = Path(str(files("resolvekit"))) / "_data" / "geo" / "countries"
_ROWS = [
    {"id": "f", "name": "Enrolment", "sex": "Female", "age": 15, "total": True},
    {"id": "m", "name": "Enrolment", "sex": "Male", "age": 1, "total": False},
    {"id": "all", "name": "Enrolment"},
]


@pytest.fixture(scope="module")
def own() -> Iterator[Resolver]:
    with Resolver.from_records(
        _ROWS, name="name", id="id", attrs="rest", cache=False, warm=False
    ) as resolver:
        yield resolver


@pytest.fixture(scope="module")
def mixed(own) -> Iterator[Resolver]:
    paths = [_COUNTRIES, own._selection.bases[0].load_path]
    with Resolver.from_datapacks(datapack_paths=paths, warm=False) as resolver:
        yield resolver


@pytest.mark.parametrize("source", ["own", "mixed"])
@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        ({"sex": "Male"}, {"custom/m"}),
        ({"sex": ["Male", "Female"]}, {"custom/m", "custom/f"}),
        ({"sex": "Female", "age": 15}, {"custom/f"}),
        ({"sex": "Female", "age": 1}, set()),
        ({"sex": "male"}, set()),
        ({"total": True}, {"custom/f"}),
        ({"total": 1}, set()),
        ({"total": np.bool_(True)}, {"custom/f"}),
        ({"total": [np.bool_(True)]}, {"custom/f"}),
        ({"total": np.array([True])}, {"custom/f"}),
        ({"age": np.bool_(True)}, set()),
        ({"age": np.array([True])}, set()),
        ({"age": 15.0}, {"custom/f"}),
    ],
)
def test_attributes_keep_only_the_records_that_have_them(
    request, source, attributes, expected
):
    resolver = request.getfixturevalue(source)
    context = {"attributes": attributes}
    result = resolver.resolve("Enrolment", context=context)
    found = {result.entity_id} if result.is_resolved else set()
    if result.is_ambiguous:
        found = {candidate.entity_id for candidate in result.candidates}
    assert found == expected
    [row] = resolver.bulk(values=["Enrolment"], context=context, output="record").source
    assert (row.status, row.entity_id) == (result.status, result.entity_id)


@pytest.mark.parametrize(
    "value", [Decimal("1.0"), b"Female", None, [], {"eq": 1}, [None]]
)
def test_attribute_values_that_nothing_can_equal_are_refused(value):
    with pytest.raises(ValueError, match="attributes"):
        ResolutionContext(attributes={"age": value})


def test_attributes_filter_every_domain(mixed):
    with pytest.warns(UserWarning, match="colour"):
        assert mixed.resolve_id("France", context={"attributes": {"colour": 1}}) is None


def test_parse_and_snap_apply_attributes(own):
    context = {"attributes": {"sex": "Male"}}
    [mention] = own.parse("Enrolment rose.", context=context).entities
    assert mention.entity_id == "custom/m"
    ids = ["custom/f", "custom/m"]
    assert own.snap(query="Enrolment", candidates=ids, context=context) == "custom/m"


@pytest.mark.parametrize(
    "context",
    [
        {"country": "GB"},
        {"country": "Germany"},
        {"parent_ids": ("custom/f",)},
        {"as_of": "2020-01-01"},
        ResolutionContext(country="GB"),
    ],
    ids=str,
)
@pytest.mark.parametrize(
    "call",
    [
        lambda r, c, d: r.resolve("Enrolment", context=c, domain=d),
        lambda r, c, d: r.resolve(None, context=c, domain=d),
        lambda r, c, d: r.bulk(
            values=["Enrolment"], context=c, domain=d, on_error="null"
        ),
        lambda r, c, d: r.snap(
            query="Enrolment", candidates=["custom/f"], context=c, domain=d
        ),
        lambda r, c, d: r.parse("Enrolment rose.", context=c, domain=d),
    ],
    ids=["resolve", "no text", "bulk", "snap", "parse"],
)
def test_a_key_that_no_searched_domain_applies_is_refused(own, mixed, call, context):
    for resolver, domain in ((own, None), (mixed, "custom")):
        with pytest.raises(UnknownContextKeyError) as caught:
            call(resolver, context, domain)
        assert caught.value.valid == ["attributes", "entity_types"]
        assert caught.value.domains == ["custom"]


def test_a_column_of_an_unusable_key_is_refused_whatever_on_error_says(own):
    values = ["Enrolment"] * 2
    columns = [
        {"country": [None, "GB"]},
        {"country": [None, None]},
        {"as_of": ["n/a", "n/a"]},
    ]
    for context in columns:
        with pytest.raises(UnknownContextKeyError):
            own.bulk(values=values, context=context, on_error="null")
        with pytest.raises(UnknownContextKeyError):
            own.bulk(values=[None, None], context=context, on_error="null")


def test_a_key_that_one_domain_applies_is_accepted(mixed):
    context = {"country": "FR"}
    assert mixed.resolve_id("France", context=context) == "country/FRA"
    assert mixed.resolve_id("Germany", context=context) is None
