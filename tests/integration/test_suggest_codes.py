"""suggest() for codes and reordered words, and its warning about time, on the countries."""

import time
import warnings
from itertools import count

import pytest

from resolvekit import ResolvekitWarning, Resolver
from resolvekit._core.model import MatchClass


def countries() -> Resolver:
    return Resolver.from_modules(module_ids=["geo.countries"], warm=False)


@pytest.mark.parametrize(
    ("text", "first"),
    [
        ("CHE", ("country/CHE", "CHE")),
        # Lower case is no code in resolve(), and starts a name of Czechia.
        ("che", ("country/CZE", "Chequia")),
        ("GB", ("country/GBR", "GB")),
        ("ZAF", ("country/ZAF", "ZAF")),
        # A name in full stays the match that is shown.
        ("USA", ("country/USA", "USA")),
    ],
)
def test_suggest_puts_the_owner_of_a_code_first(text, first):
    with countries() as resolver:
        found = resolver.suggest(text)
        assert (found[0].entity_id, found[0].matched_name) == first
        assert found[0].match_class is MatchClass.EXACT_PREFIX
        assert len({s.entity_id for s in found}) == len(found)
        assert len(resolver.suggest(text, top_k=1)) == 1
        assert resolver.suggest(text, entity_type="geo.city") == []


def test_suggest_finds_a_name_in_another_order():
    with countries() as resolver:
        for text, first in (("States United", "USA"), ("Africa South", "ZAF")):
            assert resolver.suggest(text)[0].entity_id == f"country/{first}"


def test_suggest_warns_when_time_runs_out(monkeypatch):
    # Windows has a clock that stands still for 16 ms.
    seconds = count()
    monkeypatch.setattr(time, "monotonic", lambda: float(next(seconds)))
    with countries() as resolver:
        with pytest.warns(ResolvekitWarning):
            assert resolver.suggest("ger", timeout=0.5) == []
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            assert resolver.suggest("ger", timeout=0) == []
            assert resolver.suggest("", timeout=0.5) == []
