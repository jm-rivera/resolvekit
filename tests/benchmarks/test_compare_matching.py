"""How the comparison of two versions judges an answer."""

import pytest

from scripts.benchmark.compare_matching import outcome


@pytest.mark.parametrize(
    ("expected", "found", "verdict"),
    [
        ("country/KEN", ["country/KEN"], "right"),
        ("country/KEN", ["country/UGA"], "wrong"),
        ("country/KEN", ["ambiguous"], "ambiguous"),
        ("country/KEN", [], "missing"),
        ("country/KEN", ["ambiguous", "country/UGA"], "wrong"),
        ("country/KEN|country/UGA", ["country/KEN"], "missing"),
        ("country/KEN|country/UGA", ["country/KEN", "country/UGA"], "right"),
        ("country/KEN|agency:KEN:*", ["agency:KEN:3"], "right"),
        ("country/KEN|agency:KEN:*", ["agency:UGA:3"], "wrong"),
        ("", ["country/KEN"], "wrong"),
        ("", ["ambiguous"], "right"),
        ("", [], "right"),
    ],
)
def test_outcome_of_an_answer(expected: str, found: list[str], verdict: str) -> None:
    assert outcome(expected, found) == verdict


def test_part_of_a_name_is_not_the_whole_answer() -> None:
    assert outcome("country/KEN", ["country/KEN"], whole=False) == "part"
