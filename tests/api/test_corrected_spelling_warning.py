"""Lookups that return only a value say when they corrected the spelling."""

import warnings

import pytest

import resolvekit as rk
from resolvekit import Resolver
from resolvekit.errors import ResolvekitWarning

LOOKUPS = {
    "resolve": lambda r, text: r.resolve(text, to="name"),
    "resolve_id": lambda r, text: r.resolve_id(text),
    "require_id": lambda r, text: r.require_id(text),
    "snap": lambda r, text: r.snap(query=text, candidates=["Germany", "France"]),
    "snap_output": lambda r, text: r.snap(
        query=text, candidates=["Germany"], to="iso3"
    ),
    # The candidate that the text equals is misspelt too.
    "snap_equal": lambda r, text: r.snap(query=text, candidates=[text], to="iso3"),
    "view": lambda r, text: r.to("iso3").resolve(text),
    "module": lambda _, text: rk.resolve_id(text),
}


@pytest.fixture(scope="module")
def resolver():
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as opened:
        yield opened


@pytest.mark.parametrize("lookup", LOOKUPS.values(), ids=LOOKUPS)
def test_a_corrected_spelling_is_reported_at_the_line_of_the_caller(resolver, lookup):
    with pytest.warns(ResolvekitWarning, match="Germny.*Germany") as caught:
        value = lookup(resolver, "Germny")

    assert [warning.filename for warning in caught] == [__file__]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert lookup(resolver, "Germany") == value


def test_the_best_of_several_corrections_is_reported(resolver):
    assert resolver.resolve("The Congoo").is_ambiguous
    with pytest.warns(ResolvekitWarning, match="The Congoo"):
        assert resolver.resolve_id("The Congoo", on_ambiguous="best")


def test_a_full_result_and_a_refused_correction_do_not_warn(resolver):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert resolver.resolve("Germny").is_spelling_correction
        assert resolver.resolve_id("Germny", min_tier="fts") is None
        assert resolver.snap(query="Germny", candidates=["Germny"]) == "Germny"
