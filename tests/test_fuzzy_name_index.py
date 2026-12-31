"""``FuzzyNameIndex`` must return exactly what a scan of every name returns."""

from __future__ import annotations

import random
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from rapidfuzz import fuzz, process

from resolvekit import Resolver
from resolvekit._core.engine import runner as runner_module
from resolvekit._core.engine import suggest_rank
from resolvekit._core.engine.suggest_rank import (
    SUGGEST_FUZZY_POOL_SIZE,
    FuzzyMatch,
    FuzzyNameIndex,
    SuggestCandidate,
    fuzzy_matches,
    has_ended,
    is_misspelt_name,
    sort_key,
)
from resolvekit._packs.geo import GeoPack

type Hits = list[tuple[str, float, int]]


def scan(query: str, choices: list[str], limit: int | None) -> Hits:
    """Score every row, which gives the hits the index must return."""
    return process.extract(
        query, choices, scorer=fuzz.partial_ratio, score_cutoff=70, limit=limit
    )


def assert_same(index: FuzzyNameIndex, choices: list[str], query: str) -> None:
    for limit in (1, 50, 501):
        assert index.extract(query, limit) == scan(query, choices, limit), (
            query,
            limit,
        )


def edited(rng: random.Random, text: str, alphabet: str) -> str:
    """Return *text* after up to four random edits."""
    chars = list(text)
    for _ in range(rng.randint(0, 4)):
        at = rng.randint(0, len(chars))
        chars[at : at + rng.randint(0, 1)] = rng.choice(("", rng.choice(alphabet)))
    return "".join(chars)


def random_text(rng: random.Random, alphabet: str, shortest: int, longest: int) -> str:
    return "".join(rng.choices(alphabet, k=rng.randint(shortest, longest)))


@pytest.fixture(scope="module")
def bundled_names() -> dict[str, list[str]]:
    """Return the bundled names suggest() matches fuzzily, by pack."""
    with Resolver.auto() as resolver:
        return {
            pack_id: [
                row[0] for row in runner._suggest_names_cache(None, True)(None)[0]
            ]
            for pack_id, runner in resolver._runner._runners.items()
        }


def test_matches_scan_on_bundled_names(bundled_names):
    rng = random.Random(7)
    assert {"geo", "org"} <= bundled_names.keys()
    for choices in bundled_names.values():
        index = FuzzyNameIndex(choices)
        for length in [*range(1, 16), 16, 17, 23, 24, 40, 70, 129, 300]:
            for _ in range(12):
                name = rng.choice(choices)
                begin = rng.choice((0, rng.randint(0, len(name))))
                text = " ".join([name[begin:], *rng.choices(choices, k=length // 8)])
                query = edited(rng, text[:length], "aeinrst é")
                assert_same(index, choices, query)


@pytest.mark.parametrize("alphabet", ["ab", "abcde", "aé 日ß", "01\0a"])
def test_matches_scan_on_random_strings(alphabet: str):
    """Small alphabets give repeated characters, duplicate rows and tied scores."""
    rng = random.Random(alphabet)
    for _ in range(25):
        choices = [
            random_text(rng, alphabet, 0, 15) for _ in range(rng.randint(1, 300))
        ]
        index = FuzzyNameIndex(choices)
        for length in range(1, 16):
            query = random_text(rng, alphabet, length, length)
            assert_same(index, choices, query)
            near = edited(rng, rng.choice(choices), alphabet)
            if near:
                assert_same(index, choices, near)


def test_perfect_score_means_one_string_contains_the_other():
    """The premise of answering one- and two-character queries without scoring."""
    rng = random.Random(3)
    for _ in range(20_000):
        query = random_text(rng, "abc", 1, 7)
        name = random_text(rng, "abc", 0, 7)
        contained = bool(name) and (query in name or name in query)
        score = fuzz.partial_ratio(query, name)
        assert (score == 100) == contained, (query, name)
        if len(query) <= 2:
            assert (score >= 70) == contained, (query, name)


@pytest.mark.parametrize("choices", [[], [""], ["", ""], ["a"], ["", "a", "a"]])
def test_degenerate_pools(choices: list[str]):
    index = FuzzyNameIndex(choices)
    for query in ("a", "ab", "abc", "a" * 40):
        assert_same(index, choices, query)
    assert index.extract("", 5) == []


def test_index_keeps_fuzzy_matches_unchanged(bundled_names):
    names = [
        (value, f"e{row}", "alias", False, value)
        for row, value in enumerate(bundled_names["geo"])
    ]
    index = FuzzyNameIndex([row[0] for row in names])
    for query in ("germny", "untied sta", "an", "fr"):
        assert fuzzy_matches(query, names, limit=150, index=index) == (
            fuzzy_matches(query, names, limit=150)
        )


def test_a_repeated_query_builds_no_mask_again(bundled_names):
    choices = bundled_names["org"]
    index = FuzzyNameIndex(choices)
    masks = (index._text_mask, index._edge_mask, index._count_mask)
    for length in (20, 120, 300, 1000):
        query = " ".join(choices)[:length]
        index.extract(query, 50)
        built = [mask.cache_info().misses for mask in masks]
        index.extract(query, 50)
        assert [mask.cache_info().misses for mask in masks] == built, length


@pytest.mark.parametrize("indexed", [False, True])
def test_a_query_too_long_for_every_name_scores_none(monkeypatch, indexed):
    names = [(name, name, "alias", False, name) for name in ("abc", "abcdefghij")]
    index = FuzzyNameIndex([row[0] for row in names]) if indexed else None
    [match] = fuzzy_matches("abcdefghij" + "k" * 11, names, limit=50, index=index)
    assert match.row[0] == "abcdefghij"
    monkeypatch.delattr(process, "extract")
    assert fuzzy_matches("abcdefghij" + "k" * 12, names, limit=50, index=index) == []


def test_threads_can_share_an_index(bundled_names):
    choices = bundled_names["org"]
    queries = [name[:length] for name in choices[::150] for length in (3, 6, 11)]
    index = FuzzyNameIndex(choices)
    with ThreadPoolExecutor(8) as pool:
        found = list(pool.map(lambda query: index.extract(query, 50), queries))
    assert found == [scan(query, choices, 50) for query in queries]


def test_match_rank_orders_like_sort_key():
    """The runner picks each entity's best name by ``rank`` alone."""
    rng = random.Random(5)
    kinds = ("canonical", "acronym", "alias", "endonym")
    names = [
        (name, "e", rng.choice(kinds), name)
        for name in (random_text(rng, "abc", 2, 6) for _ in range(200))
    ]
    matches = fuzzy_matches("abca", names, limit=500)
    assert len(matches) > 50
    assert sorted(matches, key=FuzzyMatch.rank) == sorted(
        matches, key=lambda match: sort_key(match.candidate())
    )


def test_the_index_is_built_only_after_several_suggestions(monkeypatch):
    monkeypatch.setattr(runner_module, "_SUGGEST_SCANS_MAX", 2)
    with Resolver.auto(warm=False) as resolver:
        results = [resolver.suggest("germny") for _ in range(4)]
        read = resolver._runner._runners["geo"]._suggest_names_cache
        assert results[0]
        assert all(result == results[0] for result in results)
        assert read(None, True)(None)[-1] is not None

    with Resolver.auto(warm=False) as resolver:
        read = resolver._runner._runners["geo"]._suggest_names_cache(None, True)
        assert [read(None)[-1] is not None for _ in range(4)] == [0, 0, 1, 1]
        # The scan gives the same names and has no one-off work to delay a query.
        assert read(time.monotonic() + 60)[-1] is None

    monkeypatch.setattr(suggest_rank, "FUZZY_AUTO_MAX_NAMES", 5)
    with Resolver.auto(warm=False) as resolver:
        read = resolver._runner._runners["geo"]._suggest_names_cache(None, False)
        assert [read(None)[-1] for _ in range(4)] == [None] * 4


@pytest.mark.parametrize("query", ["germny", "untied sta", "afr", "south amerca"])
def test_suggest_fuzzy_ranks_as_if_it_read_every_entity(query: str):
    """Reading entities in typo order must not change which ones come first."""
    with Resolver.auto() as resolver:
        runner = resolver._runner._runners["geo"]
        store = runner._require_store()
        names, *_ = runner._suggest_names_cache(None, True)(None)
        literals = runner._suggest_literals(
            query_norm=query, top_k=30, entity_type_prefixes=None, deadline=None
        )
        for top_k in (1, 3, 10, 30):
            shown = runner._suggest_fuzzy(
                literals,
                query_norm=query,
                top_k=top_k,
                entity_type_prefixes=None,
                fuzzy="auto",
                deadline=None,
            )[:top_k]
            matches = [
                match
                for match in fuzzy_matches(query, names, limit=SUGGEST_FUZZY_POOL_SIZE)
                if is_misspelt_name(query, match.row[0])
            ]
            entities = store._suggest_entities([match.row[1] for match in matches])
            everything = [*literals.values()]
            for match in matches:
                entity = entities[match.row[1]]
                candidate = match.candidate(
                    prominence=entity.prominence,
                    pack_id="geo",
                    entity_type=entity.entity_type,
                    canonical_name=entity.canonical_name,
                    ranked=entity.entity_type in GeoPack.suggest_rules.ranked_types,
                    ended=has_ended(entity),
                )
                everything.append(candidate)
            unique: dict[str, SuggestCandidate] = {}
            for candidate in sorted(everything, key=sort_key):
                unique.setdefault(candidate.entity_id, candidate)
            assert shown == list(unique.values())[:top_k]
