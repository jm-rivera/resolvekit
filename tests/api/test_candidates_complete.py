"""``candidates_complete`` says whether an ambiguous result lists every entity."""

import pytest

from resolvekit import Resolver
from resolvekit.capabilities import Candidate, Capability, DefaultMatching
from resolvekit.specs import Column


class Keep(Capability):
    """Takes out the candidates after the first *count*."""

    def __init__(self, count: int) -> None:
        self.count = count

    def rerank(self, question):
        return [
            1.0 if i < self.count else None for i in range(len(question.candidates))
        ]


class Reverse(Capability):
    def rerank(self, question):
        return [float(i) for i in range(len(question.candidates))]


class Sites(Capability):
    """Finds the sites, and accepts each as an answer."""

    def search(self, question):
        return [
            Candidate(id=f"custom/s{i:02}", score=0.9, accept=True) for i in range(12)
        ]


def resolver(namesakes: int, *capabilities: Capability, rare: int = 0) -> Resolver:
    """Return a resolver in which the first *rare* of the namesakes have a rare type."""
    rows = [
        {"id": f"n{i:02}", "name": "Zembla", "type": "x.rare" if i < rare else "x.y"}
        for i in range(namesakes)
    ] + [{"id": f"s{i:02}", "name": f"Site {i}", "type": "x.site"} for i in range(12)]
    return Resolver.from_records(
        rows,
        name="name",
        id="id",
        entity_type=Column("type"),
        capabilities=[DefaultMatching(), *capabilities],
        warm=False,
    )


@pytest.mark.parametrize(
    ("namesakes", "capability", "listed", "complete"),
    [
        (10, None, 10, True),
        (11, None, 10, False),
        (11, Reverse(), 10, False),
        (11, Keep(9), 9, True),
        (11, Keep(10), 10, True),
        (15, Keep(11), 10, False),
    ],
)
def test_it_counts_what_the_rerankers_leave(namesakes, capability, listed, complete):
    with resolver(namesakes, *filter(None, [capability])) as own:
        result = own.resolve("Zembla")
    assert result.is_ambiguous
    assert (len(result.candidates), result.candidates_complete) == (listed, complete)


def test_it_counts_the_accepted_answers_of_search():
    with resolver(2, Sites()) as own:
        result = own.resolve("Zemblaa")
    assert result.is_ambiguous and not result.candidates_complete


@pytest.mark.parametrize("rare", [1, 3, 11])
def test_a_preferred_type_settles_it(rare):
    with resolver(15, rare=rare) as own:
        result = own.resolve("Zembla", prefer_types="x.rare")
    assert result.is_resolved is (rare == 1)
    assert result.candidates_complete is (rare == 1)


def test_a_row_that_takes_the_best_candidate_is_complete():
    with resolver(15) as own:
        row = own.bulk(["Zembla"], on_ambiguous="best").values[0]
    assert row.is_resolved and row.candidates_complete


@pytest.mark.parametrize(("subregions", "complete"), [(3, True), (11, False)])
def test_a_tie_of_a_preferred_type_replaces_a_match(subregions, complete):
    kinds = ["geo.country", *["geo.region"] * 12, *["geo.subregion"] * subregions]
    rows = [{"id": f"{i:02}", "name": "Zembla", "type": t} for i, t in enumerate(kinds)]
    with Resolver.from_records(
        rows, name="name", id="id", domain="geo", entity_type=Column("type"), warm=False
    ) as own:
        country = own.resolve("Zembla")
        tied = own.resolve("Zembla", prefer_types="geo.subregion")
    assert country.is_resolved and country.candidates_complete
    assert tied.is_ambiguous and tied.candidates_complete is complete
    assert {c.entity_type for c in tied.candidates} == {"geo.subregion"}
    assert ("leaves out 1 with" in repr(tied)) is not complete
