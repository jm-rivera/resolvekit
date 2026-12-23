"""SymSpellIndex must give exactly what plain symspellpy gives."""

import random
import threading
from importlib.resources import files
from pathlib import Path

import pytest

pytest.importorskip("symspellpy")

from symspellpy import SymSpell, Verbosity

from resolvekit.shared.sources import _symspell_index
from resolvekit.shared.sources._symspell_index import SymSpellIndex

ALPHABET = "abcdeinorst é中'-"
# Small alphabets give repeated letters, short words and equal counts.
TINY_ALPHABET = "abé"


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
    pair = (
        SymSpell(max_distance, prefix_length),
        SymSpellIndex(max_distance, prefix_length),
    )
    for term, count in entries:
        created = {index.create_dictionary_entry(term, count) for index in pair}
        assert len(created) == 1
    return pair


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


def _assert_same_index(plain: SymSpell, index: SymSpellIndex) -> None:
    assert index.words == plain.words
    assert index.deletes == plain.deletes
    assert index.below_threshold_words == plain.below_threshold_words
    assert index._max_length == plain._max_length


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
    assert not index.replaced_words


@pytest.mark.parametrize("domain", ["geo", "org"])
def test_matches_symspellpy_on_bundled_dictionaries(domain: str) -> None:
    entries = _bundled_entries(domain)
    plain, index = _pair(entries)
    _assert_same_index(plain, index)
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
        _assert_same_index(plain, index)
        terms = [term for term, _ in entries] or ["ab"]
        _assert_same_results(plain, index, _queries(rng, terms, TINY_ALPHABET, 60))


def test_matches_symspellpy_with_bigrams(tmp_path: Path) -> None:
    rng = random.Random("bigrams")
    entries = _random_entries(rng, 120)
    plain, index = _pair(entries)
    terms = [term for term, _ in entries]
    queries = _queries(rng, terms, TINY_ALPHABET, 150)
    queries += [rng.choice(terms) + rng.choice(terms) for _ in range(100)]
    _assert_same_results(plain, index, queries)

    bigrams = tmp_path / "bigrams.txt"
    bigrams.write_text(
        "".join(
            f"{rng.choice(terms)} {rng.choice(terms)} {rng.randint(1, 9)}\n"
            for _ in range(3000)
        ),
        encoding="utf-8",
    )
    for each in (plain, index):
        assert each.load_bigram_dictionary(bigrams, 0, 2, encoding="utf-8")
    _assert_same_results(plain, index, queries)


def test_every_index_change_is_seen_by_the_next_lookup() -> None:
    """Entries are added, recounted and deleted, before and after a build ends."""
    rng = random.Random("changes")
    plain, index = _pair(_random_entries(rng, 60))
    for step in range(120):
        if step % 9 == 0:
            index.forget_prefixes()
        words = list(plain.words)
        if step % 3 == 0:
            word = rng.choice(words)
            assert index.delete_dictionary_entry(word)
            plain.delete_dictionary_entry(word)
        else:
            [entry] = _random_entries(rng, 1)
            if step % 3 == 1:
                entry = (rng.choice(words), entry[1])
            index.create_dictionary_entry(*entry)
            plain.create_dictionary_entry(*entry)
        _assert_same_index(plain, index)
        _assert_same_results(plain, index, _queries(rng, words, TINY_ALPHABET, 4))


@pytest.mark.parametrize("count_threshold", [0, 3])
def test_matches_symspellpy_with_other_count_thresholds(count_threshold: int) -> None:
    rng = random.Random(count_threshold)
    pair = [
        cls(2, 7, count_threshold=count_threshold) for cls in (SymSpell, SymSpellIndex)
    ]
    for term, _ in _random_entries(rng, 400):
        count = rng.randint(-1, 3)
        for index in pair:
            index.create_dictionary_entry(term, count)
    _assert_same_index(*pair)
    _assert_same_results(*pair, _queries(rng, ["ab", "abab"], TINY_ALPHABET, 60))


def test_pickle_replaces_the_index_and_can_be_extended() -> None:
    rng = random.Random("pickle")
    first, second = _random_entries(rng, 80), _random_entries(rng, 80)
    plain, index = _pair(first)
    queries = _queries(rng, [term for term, _ in first], TINY_ALPHABET, 40)

    _, loaded = _pair(second)
    for query in queries:  # Fill the caches that loading must empty.
        loaded.lookup(query, Verbosity.CLOSEST, 2)
        loaded.lookup_compound(query, 2)
    payload = index.save_pickle(compressed=False, to_bytes=True)
    assert loaded.load_pickle(payload, compressed=False, from_bytes=True)
    _assert_same_index(plain, loaded)
    _assert_same_results(plain, loaded, queries)

    for entry in second:
        plain.create_dictionary_entry(*entry)
        loaded.create_dictionary_entry(*entry)
    _assert_same_index(plain, loaded)
    _assert_same_results(plain, loaded, queries)


def test_other_options_go_to_symspellpy() -> None:
    plain, index = _pair([("france", 5), ("paris", 3), ("united", 2)])
    for options in ({"include_unknown": True}, {"transfer_casing": True}):
        for query in ("Farnce", "zzzzzz"):
            assert _items(index.lookup(query, Verbosity.TOP, 2, **options)) == _items(
                plain.lookup(query, Verbosity.TOP, 2, **options)
            )
    for options in ({"ignore_non_words": True}, {"transfer_casing": True}):
        assert _items(index.lookup_compound("Farnce 12 pariis", 2, **options)) == (
            _items(plain.lookup_compound("Farnce 12 pariis", 2, **options))
        )
    with pytest.raises(ValueError, match="distance too large"):
        index.lookup("france", Verbosity.TOP, 3)
    with pytest.raises(ValueError, match="distance too large"):
        index.lookup_compound("france", 3)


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


def test_lookups_do_not_add_to_the_index_and_caches_are_bounded(monkeypatch) -> None:
    monkeypatch.setattr(_symspell_index, "_CACHE_MAX", 10)
    rng = random.Random("bounds")
    plain, index = _pair(_random_entries(rng, 60))
    queries = _queries(rng, list(plain.words), TINY_ALPHABET, 100)
    _assert_same_results(plain, index, queries)
    _assert_same_index(plain, index)
    assert len(index._matches) <= 10
    assert len(index._corrections) <= 10


def _deferred(entries: list[tuple[str, int]], *args: int) -> SymSpellIndex:
    index = SymSpellIndex(*args)
    index.defer_buckets()
    for term, count in entries:
        index.create_dictionary_entry(term, count)
    return index


@pytest.mark.parametrize("domain", ["geo", "org"])
def test_deferred_index_scans_with_the_same_results(
    domain: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_symspell_index, "_MAX_SCANS", 10**9)
    entries = _bundled_entries(domain)
    plain, _ = _pair(entries)
    index = _deferred(entries, 2, 7)
    queries = _queries(
        random.Random(domain), [term for term, _ in entries], ALPHABET, 80
    )
    _assert_same_results(plain, index, queries)
    assert not index.deletes

    index.build_buckets()
    _assert_same_index(plain, index)
    _assert_same_results(plain, index, queries)


@pytest.mark.parametrize(
    ("max_distance", "prefix_length"), [(0, 1), (1, 2), (1, 7), (2, 3), (2, 7), (3, 5)]
)
def test_deferred_index_scans_short_tied_words(
    max_distance: int, prefix_length: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_symspell_index, "_MAX_SCANS", 10**9)
    rng = random.Random(f"deferred{max_distance}{prefix_length}")
    for size in (0, 1, 5, 60, 250):
        entries = _random_entries(rng, size)
        plain, _ = _pair(entries, max_distance, prefix_length)
        index = _deferred(entries, max_distance, prefix_length)
        terms = [term for term, _ in entries] or ["ab"]
        _assert_same_results(plain, index, _queries(rng, terms, TINY_ALPHABET, 60))
        index.build_buckets()
        _assert_same_index(plain, index)


def test_many_scans_build_the_buckets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_symspell_index, "_MAX_SCANS", 3)
    entries = [("france", 5), ("paris", 3), ("united", 2)]
    plain, _ = _pair(entries)
    index = _deferred(entries, 2, 7)
    for query in ("farnce", "pariis", "untied"):
        index.lookup(query, Verbosity.CLOSEST, 2)
    assert not index.deletes
    index.lookup("frannce", Verbosity.CLOSEST, 2)
    _assert_same_index(plain, index)


def test_lookups_do_not_wait_for_a_build_under_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_symspell_index, "_MAX_SCANS", 0)
    entries = _random_entries(random.Random("threads"), 60)
    plain, _ = _pair(entries)
    index = _deferred(entries, 2, 7)
    halfway, resume = threading.Event(), threading.Event()

    def pace(words):
        for i, word in enumerate(words):
            if i == 20:
                halfway.set()
                assert resume.wait(30)
            yield word

    thread = threading.Thread(target=index.build_buckets, args=(pace,), daemon=True)
    thread.start()
    assert halfway.wait(10)
    queries = _queries(random.Random(1), list(plain.words), TINY_ALPHABET, 40)
    _assert_same_results(plain, index, queries)
    resume.set()
    thread.join(10)
    _assert_same_index(plain, index)

    # A forked child has no thread to finish what the parent's had started.
    half_built = _deferred(entries, 2, 7)
    half_built._index_word("france")
    half_built.reset_after_fork()
    half_built.build_buckets()
    _assert_same_index(plain, half_built)


def test_changes_to_a_deferred_index_are_indexed_first(tmp_path: Path) -> None:
    entries = _random_entries(random.Random("changes"), 60)
    plain, _ = _pair(entries)
    word = next(iter(plain.words))
    index = _deferred(entries, 2, 7)
    copy = SymSpellIndex(2, 7)
    payload = index.save_pickle(compressed=False, to_bytes=True)
    assert copy.load_pickle(payload, compressed=False, from_bytes=True)
    _assert_same_index(plain, copy)

    index = _deferred(entries, 2, 7)
    assert index.delete_dictionary_entry(word)
    plain.delete_dictionary_entry(word)
    _assert_same_index(plain, index)
    with pytest.raises(ValueError, match="empty index"):
        index.defer_buckets()
