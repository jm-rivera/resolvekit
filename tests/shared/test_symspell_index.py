"""SymSpellIndex must give exactly what plain symspellpy gives."""

import random
import struct
import sys
import threading
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from importlib.resources import files
from pathlib import Path

import pytest

pytest.importorskip("symspellpy")

from symspellpy import SymSpell, Verbosity

from resolvekit._shared.sources import _symspell_index
from resolvekit._shared.sources._symspell_index import SymSpellIndex

ALPHABET = "abcdeinorst é中'-"
# Small alphabets give repeated letters, short words and equal counts.
TINY_ALPHABET = "abé"


@pytest.fixture(params=["small", "large"], autouse=True)
def matcher(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run every test with both ways to find the near words."""
    limit = 10**9 if request.param == "small" else -1
    monkeypatch.setattr(_symspell_index, "_SMALL_INDEX_WORDS", limit)


def _bundled_entries(domain: str) -> list[tuple[str, int]]:
    root = Path(str(files("resolvekit"))) / "_data" / domain
    entries = []
    for path in sorted(root.glob("*/symspell.dict")):
        for line in path.read_text(encoding="utf-8").splitlines():
            term, count = line.split("\t")
            entries.append((term, int(count)))
    assert entries
    return entries


def _random_entries(rng: random.Random, number: int) -> list[tuple[str, int]]:
    return [
        (
            "".join(rng.choices(TINY_ALPHABET, k=rng.randint(1, 10))),
            rng.choice([1, 1, 1, 2, 10**12]),
        )
        for _ in range(number)
    ]


def _pair(
    entries: list[tuple[str, int]], max_distance: int = 2, prefix_length: int = 7
) -> tuple[SymSpell, SymSpellIndex]:
    plain = SymSpell(max_distance, prefix_length)
    for term, count in entries:
        plain.create_dictionary_entry(term, count)
    index = SymSpellIndex(max_distance, prefix_length)
    index.load(plain.words)
    assert list(index.words.items()) == list(plain.words.items())
    assert index.word_count == plain.word_count
    return plain, index


def _edit(rng: random.Random, text: str, alphabet: str) -> str:
    chars = list(text)
    for _ in range(rng.randint(0, 3)):
        i = rng.randint(0, len(chars))
        match rng.randrange(4):
            case 0:
                chars.insert(i, rng.choice(alphabet))
            case 1:
                del chars[i : i + 1]
            case 2:
                chars[i : i + 1] = rng.choice(alphabet)
            case 3:
                chars[i : i + 2] = reversed(chars[i : i + 2])
    return "".join(chars)


def _queries(
    rng: random.Random, terms: list[str], alphabet: str, number: int
) -> list[str]:
    queries = [""]
    for i in range(number):
        term = rng.choice(terms)
        match i % 4:
            case 0:
                term = "".join(rng.choices(alphabet, k=rng.randint(1, 9)))
            case 1:
                term += rng.choice([" ", ""]) + rng.choice(terms)
        queries.append(_edit(rng, term, alphabet))
    return queries


def _items(suggestions: list) -> list[tuple[str, int, int]]:
    return [(item.term, item.distance, item.count) for item in suggestions]


def _assert_same_results(
    plain: SymSpell, index: SymSpellIndex, queries: list[str]
) -> None:
    limit = plain._max_dictionary_edit_distance
    # The second pass reads the caches, which compound lookups have used too.
    for query in queries * 2:
        for max_distance in range(limit + 1):
            for verbosity in Verbosity:
                assert _items(index.lookup(query, verbosity, max_distance)) == _items(
                    plain.lookup(query, verbosity, max_distance)
                ), (query, verbosity, max_distance)
            assert _items(index.lookup_compound(query, max_distance)) == _items(
                plain.lookup_compound(query, max_distance)
            ), (query, max_distance)


@pytest.mark.parametrize("domain", ["geo", "org"])
def test_matches_symspellpy_on_bundled_dictionaries(domain: str) -> None:
    entries = _bundled_entries(domain)
    plain, index = _pair(entries)
    queries = _queries(
        random.Random(domain), [term for term, _ in entries], ALPHABET, 250
    )
    _assert_same_results(plain, index, queries)


@pytest.mark.parametrize(
    ("max_distance", "prefix_length"), [(0, 1), (1, 2), (1, 7), (2, 3), (2, 7), (3, 5)]
)
def test_matches_symspellpy_on_short_tied_words(
    max_distance: int, prefix_length: int
) -> None:
    rng = random.Random(f"{max_distance}{prefix_length}")
    for size in (0, 1, 5, 60, 250):
        entries = _random_entries(rng, size)
        plain, index = _pair(entries, max_distance, prefix_length)
        terms = [term for term, _ in entries] or ["ab"]
        _assert_same_results(plain, index, _queries(rng, terms, TINY_ALPHABET, 60))


def test_matches_symspellpy_on_many_words_of_one_length() -> None:
    """The words are compared 64 at a time, and most lengths have more than that."""
    rng = random.Random("one length")
    entries = [
        ("".join(rng.choices("abc", k=rng.choice([6, 7, 7, 8]))), rng.choice([1, 1, 2]))
        for _ in range(3000)
    ]
    plain, index = _pair(entries)
    queries = _queries(rng, [term for term, _ in entries], "abc", 60)
    _assert_same_results(plain, index, queries)


def test_matches_symspellpy_on_long_words_and_shared_codes() -> None:
    """Characters whose code points end in the same byte are still told apart."""
    rng = random.Random("codes")
    alphabet = "a\u0161\u4e61\U0001f661\x00"  # All end in 0x61, except the last.
    entries = [
        ("".join(rng.choices(alphabet, k=rng.choice([1, 2, 3, 5, 9, 70]))), 1)
        for _ in range(300)
    ]
    plain, index = _pair(entries)
    queries = _queries(rng, [term for term, _ in entries], alphabet, 60)
    _assert_same_results(plain, index, queries)


def test_words_can_be_replaced_from_bytes() -> None:
    rng = random.Random("bytes")
    first, second = _random_entries(rng, 80), _random_entries(rng, 80)
    plain, index = _pair(first)
    queries = _queries(rng, [term for term, _ in first], TINY_ALPHABET, 40)

    _, loaded = _pair(second)
    for query in queries:  # Fill the caches that loading must empty.
        loaded.lookup(query, Verbosity.CLOSEST, 2)
        loaded.lookup_compound(query, 2)
    loaded.load_bytes(index.to_bytes())
    assert list(loaded.words.items()) == list(plain.words.items())
    _assert_same_results(plain, loaded, queries)

    for payload in (b"", index.to_bytes()[:-1], index.to_bytes() + b"x"):
        with pytest.raises((ValueError, struct.error)):
            loaded.load_bytes(payload)
    _assert_same_results(plain, loaded, queries)


def test_distance_must_be_within_the_maximum() -> None:
    _, index = _pair([("france", 5)])
    for distance in (-1, 3):
        with pytest.raises(ValueError, match="distance"):
            index.lookup("france", Verbosity.TOP, distance)
        with pytest.raises(ValueError, match="distance"):
            index.lookup_compound("france", distance)
    with pytest.raises(ValueError, match="prefix"):
        SymSpellIndex(2, 2)


def test_has_near_finds_words_within_the_distance() -> None:
    _, index = _pair([("france", 5), ("paris", 3)])
    assert sorted(index.iter_words()) == ["france", "paris"]
    assert index.has_near("farnce", 1)
    assert not index.has_near("pris x", 1)
    empty = index.empty_copy()
    assert (empty.word_count, empty.has_near("paris", 2)) == (0, False)


def test_matches_symspellpy_on_words_run_together() -> None:
    """A split is tried only where the index has the parts that it needs."""
    rng = random.Random("split")
    for size in (3, 8, 20, 60):
        entries = [
            ("".join(rng.choices("ab ", k=rng.randint(1, 5))).strip() or "a", 1)
            for _ in range(size)
        ]
        plain, index = _pair(entries)
        terms = [term for term, _ in entries]
        for _ in range(250):
            word = rng.choice(terms) + rng.choice(["", "x", "b"]) + rng.choice(terms)
            query = _edit(rng, word.replace(" ", ""), "ab")
            for distance in (1, 2):
                assert _items(index.lookup_compound(query, distance)) == _items(
                    plain.lookup_compound(query, distance)
                ), (query, distance, terms)


def test_changing_a_result_does_not_change_the_next() -> None:
    _, index = _pair([("france", 5)])
    for find in (
        lambda: index.lookup("farnce", Verbosity.CLOSEST, 2),
        lambda: index.lookup_compound("farnce", 2),
    ):
        suggestions = find()
        suggestions[0].distance += 1
        suggestions.clear()
        assert _items(find()) == [("france", 1, 5)]


def test_caches_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_symspell_index, "_CACHE_MAX", 10)
    rng = random.Random("bounds")
    plain, index = _pair(_random_entries(rng, 60))
    _assert_same_results(
        plain, index, _queries(rng, list(plain.words), TINY_ALPHABET, 100)
    )
    assert len(index._matches) <= 10
    assert len(index._corrections) <= 10


def test_memory_is_bounded_for_queries_in_many_scripts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Memory stops growing, whatever the letters of the queries."""
    monkeypatch.setattr(_symspell_index, "_CACHE_MAX", 10)
    rng = random.Random("scripts")
    alphabet = [chr(code) for code in range(0x400, 0x600)]
    index = SymSpellIndex()
    index.load({"".join(rng.choices(alphabet, k=10)): 1 for _ in range(4000)})
    # The trace covers every thread, and a resolver of another test may still warm up.
    for thread in threading.enumerate():
        if thread.name == "resolvekit-warm":
            thread.join(30)
    tracemalloc.start()
    try:
        for _ in range(1500):
            query = "".join(rng.choices(alphabet, k=rng.randint(8, 12)))
            index.lookup(query, Verbosity.CLOSEST, 2)
        used, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert used < 250 * index.word_count


def test_loading_does_not_keep_the_payload() -> None:
    _, index = _pair([("france", 5), ("paris", 3), ("lyon", 2)])
    payload = index.to_bytes()
    references = sys.getrefcount(payload)
    loaded = SymSpellIndex()
    loaded.load_bytes(payload)
    loaded.lookup("farnce", Verbosity.TOP, 2)
    assert sys.getrefcount(payload) == references
    assert loaded.to_bytes() == payload


def test_lookups_on_other_threads_during_a_load_see_one_set_of_words() -> None:
    rng = random.Random("threads")
    pairs = [_pair(_random_entries(rng, size)) for size in (40, 200)]
    queries = _queries(rng, ["ab", "abéab"], TINY_ALPHABET, 40)
    expected = {
        query: [_items(plain.lookup(query, Verbosity.ALL, 2)) for plain, _ in pairs]
        for query in queries
    }
    payloads = [index.to_bytes() for _, index in pairs]
    _, shared = _pair([])
    shared.load_bytes(payloads[0])

    def look_up(_: int) -> bool:
        return all(
            _items(shared.lookup(query, Verbosity.ALL, 2)) in expected[query]
            for query in queries
        )

    with ThreadPoolExecutor(4) as pool:
        found = [pool.submit(look_up, i) for i in range(60)]
        while not all(future.done() for future in found):
            for payload in payloads:
                shared.load_bytes(payload)
    assert all(future.result() for future in found)
