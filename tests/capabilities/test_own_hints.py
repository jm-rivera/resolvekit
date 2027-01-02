"""Hints: values in the context that only capabilities of your own read."""

import numpy as np
import pandas as pd
import polars as pl
import pytest

import resolvekit as rk
from resolvekit import ResolutionContext, Resolver
from resolvekit.capabilities import Capability, DefaultMatching, ForDomain, Match
from resolvekit.errors import UnknownContextKeyError

MINISTRIES = [
    {"id": "health", "name": "Ministry of Health", "size": 1},
    {"id": "education", "name": "Ministry of Education", "size": 2},
]


class BySector(Capability):
    """Reads "the Ministry" by the sector of the row, and records what it was told."""

    hint_keys = frozenset({"sector", "year"})

    def __init__(self):
        self.told = []

    def match(self, question):
        sector = question.context.hints.get("sector")
        self.told.append(dict(question.context.hints))
        if question.text == "the Ministry" and sector:
            return Match(id=f"custom/{sector}")
        return None


@pytest.fixture
def reads():
    return BySector()


@pytest.fixture
def resolver(reads):
    with Resolver.from_records(
        MINISTRIES,
        id="id",
        name="name",
        attrs=["size"],
        capabilities=[reads],
        cache=False,
        warm=False,
    ) as opened:
        yield opened


def test_one_text_with_a_hint(resolver):
    for sector in ("health", "education", None):
        context = {"hints": {"sector": sector}}
        expected = f"custom/{sector}" if sector else None
        for given in (context, ResolutionContext(**context)):
            result = resolver.resolve("the Ministry", context=given)
            assert result.entity_id == expected
        assert resolver.resolve(
            "the Ministry", context=context
        ).explain().entity_id == (expected)


SECTORS = ["health", None, "education", "health"]


@pytest.mark.parametrize(
    "column",
    [pd.Series, pl.Series, lambda values: np.array(values, dtype=object)],
    ids=["pandas", "polars", "numpy"],
)
def test_bulk_takes_one_value_for_each_row(resolver, reads, column):
    rows = resolver.bulk(
        values=["the Ministry"] * 4,
        context={"hints": {"sector": column(SECTORS), "year": 2020}},
        to=None,
    )
    assert [row.entity_id for row in rows] == [
        "custom/health",
        None,
        "custom/education",
        "custom/health",
    ]
    # Equal rows share a question, and a row without a value has no hint.
    assert reads.told == [
        {"sector": "health", "year": 2020},
        {"year": 2020},
        {"sector": "education", "year": 2020},
    ]


def test_hints_vary_beside_the_other_keys(resolver):
    rows = resolver.bulk(
        values=["the Ministry"] * 3,
        context={
            "attributes": {"size": 1},
            "hints": {"sector": pd.Series(["health", "education", "health"])},
        },
        to=None,
    )
    assert [row.entity_id for row in rows] == ["custom/health", None, "custom/health"]


def test_polars_expressions_take_a_value_from_each_row(resolver):
    import resolvekit.polars  # noqa: F401  # Registers the namespace.

    frame = pl.DataFrame({"text": ["the Ministry"] * 4, "sector": SECTORS})
    health = "Ministry of Health"
    expected = [health, None, "Ministry of Education", health]
    with rk.override(resolver):
        for sector in (pl.col("sector"), pl.Series(SECTORS)):
            found = frame.select(
                pl.col("text").resolvekit.resolve(
                    to="name", context={"hints": {"sector": sector}}
                )
            ).to_series()
            assert found.to_list() == expected


@pytest.mark.parametrize("value", [["health"], ("health",), {"a": 1}, {"health"}])
def test_a_hint_is_one_value(resolver, value):
    """A list is no column, in bulk() as in the other methods."""
    context = {"hints": {"sector": value}}
    for call in (
        lambda: resolver.resolve("the Ministry", context=context),
        lambda: resolver.bulk(values=["the Ministry"], context=context),
        lambda: resolver.parse("the Ministry", context=context),
        lambda: ResolutionContext(**context),
    ):
        with pytest.raises(ValueError, match="sector"):
            call()


def test_a_column_of_hints_has_a_value_for_each_row(resolver):
    with pytest.raises(ValueError, match="sector"):
        resolver.bulk(
            values=["the Ministry"] * 2,
            context={"hints": {"sector": pd.Series(["health"])}},
        )


def test_an_undeclared_hint_is_refused(resolver):
    column = pd.Series(["health"])
    for call in (
        lambda hints: resolver.resolve("zzqx", context={"hints": hints}),
        lambda hints: resolver.resolve("zzqx", context=ResolutionContext(hints=hints)),
        lambda hints: resolver.parse("zzqx", context={"hints": hints}),
        lambda hints: resolver.bulk(values=["zzqx"], context={"hints": hints}),
        lambda hints: resolver.bulk(
            values=["zzqx"], context={"hints": dict.fromkeys(hints, column)}
        ),
    ):
        with pytest.raises(UnknownContextKeyError) as raised:
            call({"sectr": "health", "sector": "health"})
        assert raised.value.unknown == ["hints.sectr"]
        assert raised.value.valid == ["hints.sector", "hints.year"]
        assert raised.value.domains == ["custom"]


def test_an_undeclared_hint_without_a_value_is_not_given(resolver):
    context = {"hints": {"sectr": None}}
    name, found = "Ministry of Health", "custom/health"
    assert resolver.resolve_id(name, context=context) == found
    [row] = resolver.bulk(values=[name], context=context, to=None)
    assert row.entity_id == found
    assert resolver.parse(name, context=context).entities[0].entity_id == found


def test_only_capabilities_of_the_searched_domains_declare_hints():
    with Resolver.auto(
        domains=["geo", "org"],
        warm=False,
        capabilities=[DefaultMatching(), ForDomain("geo", [BySector()])],
    ) as resolver:
        context = {"hints": {"year": 2020}}
        assert resolver.resolve_id("Kenya", context=context) == "country/KEN"
        with pytest.raises(UnknownContextKeyError) as raised:
            resolver.resolve("Kenya", context=context, domain="org")
        assert (raised.value.valid, raised.value.domains) == ([], ["org"])


def test_a_hint_restricts_no_stored_record(resolver):
    context = {"hints": {"sector": "health"}}
    assert (
        resolver.resolve_id("Ministry of Education", context=context)
        == "custom/education"
    )
