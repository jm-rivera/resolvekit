"""lookup_compound is skipped only when it cannot find a stored name."""

import gc
import time
import weakref
from collections.abc import Iterator
from itertools import product
from pathlib import Path

import pytest

pytest.importorskip("symspellpy")

from rapidfuzz.distance import OSA
from symspellpy import Verbosity

from resolvekit._shared.sources import _name_gap
from resolvekit._shared.sources._symspell_index import SymSpellIndex
from resolvekit._shared.sources.symspell_base import SymSpellSource
from tests.shared.test_symspell_short_query_gate import _NameStore

WORDS = ["united", "states", "france"]


class _ListedStore(_NameStore):
    """A store that lists its names and counts scans and closed scans."""

    _rows_are_fixed = True

    def __init__(self, *names: str) -> None:
        super().__init__({name: [f"country/{name}"] for name in names})
        self.scans = self.closed = self.rows = 0

    def iter_names(self, **_: object) -> Iterator[tuple[str, str]]:
        self.scans += 1
        try:
            for name, [entity_id] in self._names.items():
                self.rows += 1
                yield name, entity_id
        finally:
            self.closed += 1


def _dictionary(path: Path, terms: list[str]) -> str:
    path.write_text("".join(f"{term}\t1\n" for term in terms), encoding="utf-8")
    return str(path)


@pytest.fixture
def source(tmp_path: Path) -> SymSpellSource:
    source = SymSpellSource(
        name="skip",
        domain="x",
        dictionary_path=_dictionary(tmp_path / "words.dict", WORDS),
    )
    source.warm()
    return source


@pytest.fixture
def compounds(source: SymSpellSource, monkeypatch) -> list[str]:
    """Return the queries that reach lookup_compound."""
    calls: list[str] = []
    original = source._sym_spell.lookup_compound

    def spy(phrase: str, max_edit_distance: int) -> list:
        calls.append(phrase)
        return original(phrase, max_edit_distance)

    monkeypatch.setattr(source._sym_spell, "lookup_compound", spy)
    return calls


def _unskipped(monkeypatch) -> None:
    monkeypatch.setattr(_name_gap.NameGap, "may_have_near", lambda *_, **__: True)


def _may_find(source, text, store, deadline=None) -> bool:
    return source._gap.may_have_near(
        text, store, source, max_distance=2, deadline=deadline
    )


def _found(source: SymSpellSource, query: str, store: _NameStore) -> list[str]:
    return [e.entity_id for e in source._generate_with_symspell(query, store, 10)]


def test_covered_store_skips_compound_with_the_same_evidence(
    source, compounds, monkeypatch
) -> None:
    store = _ListedStore(*WORDS)
    queries = ["untied staets", "unknown place", "united zzzzzz"]

    skipped = [_found(source, query, store) for query in queries]
    assert compounds == []
    assert (store.scans, store.closed) == (1, 1)

    _unskipped(monkeypatch)
    assert [_found(source, query, store) for query in queries] == skipped
    assert compounds == queries


def test_a_query_with_a_deadline_does_not_read_the_names(source) -> None:
    store = _ListedStore(*WORDS)
    assert _may_find(source, "unknown place", store, deadline=time.monotonic() + 60)
    assert store.scans == 0
    assert not _may_find(source, "unknown place", store)


def test_compound_runs_only_near_a_name_missing_from_the_dictionary(
    source, compounds, monkeypatch
) -> None:
    store = _ListedStore("united states", *WORDS)
    queries = ["untied staets", "unknown place", "united zzzzzz"]

    skipped = [_found(source, query, store) for query in queries]
    assert skipped == [["country/united states"], [], []]
    assert compounds == queries[:1]
    assert (store.scans, store.closed) == (1, 1)

    _unskipped(monkeypatch)
    assert [_found(source, query, store) for query in queries] == skipped


def test_compound_always_runs_if_too_many_names_are_missing(
    source, compounds, monkeypatch
) -> None:
    monkeypatch.setattr(_name_gap, "_GAP_MAX_NAMES", 1)
    store = _ListedStore("chad", "kenya", *WORDS)
    for _ in range(2):
        _found(source, "unknown place", store)
    assert len(compounds) == 2
    # The scan stops at the second missing name, once, and is closed.
    assert (store.scans, store.rows, store.closed) == (1, 2, 1)


def test_sources_that_split_the_names_skip_compound(
    source, compounds, tmp_path: Path, monkeypatch
) -> None:
    other = SymSpellSource(
        name="other",
        domain="x",
        dictionary_path=_dictionary(tmp_path / "other.dict", ["united states"]),
    )
    other.share_gap_with(source)
    store = _ListedStore("united states", *WORDS)

    # The other index is not loaded for this, and its names may be near.
    _found(source, "unknown place", store)
    assert compounds == ["unknown place"]
    assert other._sym_spell is None

    other.warm()
    queries = ["unknown place", "untied staets", "frnace x"]
    skipped = [
        _found(each, query, store) for each in (source, other) for query in queries
    ]
    # The other index has a name near the second query, which compound finds too.
    assert skipped[1] == skipped[4] == ["country/united states"]
    assert compounds == ["unknown place", "untied staets"]
    assert store.scans == 1

    _unskipped(monkeypatch)
    assert skipped == [
        _found(each, query, store) for each in (source, other) for query in queries
    ]


def test_sources_with_other_distances_cannot_share_a_gap(source) -> None:
    other = SymSpellSource(name="other", domain="x", max_edit_distance=1)
    with pytest.raises(ValueError, match="edit distances"):
        other.share_gap_with(source)


def test_suggestions_without_evidence_still_run_compound(
    source, compounds, tmp_path: Path
) -> None:
    """The dictionary may have a word near the query that the store does not."""
    source.load_additional_dictionary(
        _dictionary(tmp_path / "extra.dict", ["united statez"])
    )
    store = _ListedStore(*WORDS)

    assert _found(source, "united statezz", store) == []
    assert compounds == ["united statezz"]


def test_names_are_compared_again_after_a_dictionary_is_added(
    source, compounds, tmp_path: Path
) -> None:
    store = _ListedStore("costa rica", *WORDS)
    _found(source, "costaa ricaa", store)
    assert compounds == ["costaa ricaa"]

    source.load_additional_dictionary(
        _dictionary(tmp_path / "extra.dict", ["costa rica"])
    )
    assert _found(source, "costaa ricaa", store) == ["country/costa rica"]
    _found(source, "unknown place", store)
    assert compounds == ["costaa ricaa"]
    assert store.scans == 2


def test_replacing_an_unbuilt_dictionary_forgets_the_missing_names(source) -> None:
    store = _ListedStore(*WORDS)
    assert not _may_find(source, "unknown place", store)
    source._built = False
    source.load_dictionary("other.dict")
    assert store not in source._gap._gaps


def test_stores_that_cannot_list_names_run_compound(source, compounds) -> None:
    class Unhashable(_ListedStore):
        __hash__ = None  # type: ignore[assignment]

    class Failing(_ListedStore):
        def iter_names(self, **_: object) -> Iterator[tuple[str, str]]:
            yield "france", "country/france"
            raise OSError("disk")

    # _NameStore keeps the default iter_names, which raises NotImplementedError.
    for store in (_NameStore({}), Unhashable("france"), Failing("france")):
        _found(source, "unknown place", store)
    assert len(compounds) == 3


def test_a_failed_read_of_the_names_is_tried_again(source, monkeypatch) -> None:
    store = _ListedStore(*WORDS)
    with monkeypatch.context() as patch:
        patch.setattr(store, "iter_names", lambda: 1 / 0)
        assert _may_find(source, "unknown place", store)
    assert not _may_find(source, "unknown place", store)


def test_a_failed_read_keeps_what_another_thread_found(source, monkeypatch) -> None:
    store = _ListedStore(*WORDS)
    read = store.iter_names

    def fail_after_another_query() -> Iterator[tuple[str, str]]:
        monkeypatch.setattr(store, "iter_names", read)
        assert not _may_find(source, "unknown place", store)
        raise OSError("disk")

    monkeypatch.setattr(store, "iter_names", fail_after_another_query)
    _may_find(source, "unknown place", store)
    assert not _may_find(source, "unknown place", store)
    assert store.scans == 1


def test_a_store_that_can_gain_names_runs_compound(source, compounds) -> None:
    store = _ListedStore(*WORDS)
    store._rows_are_fixed = False
    assert _found(source, "untied staets", store) == []

    store._names["united states"] = ["country/united states"]
    assert _found(source, "untied staets", store) == ["country/united states"]


def test_a_large_store_is_read_once_enough_queries_would_gain(
    source, compounds, monkeypatch
) -> None:
    store = _ListedStore(*WORDS)
    monkeypatch.setattr(_name_gap, "_QUICK_CHECK_WORDS", 2)
    monkeypatch.setattr(_name_gap, "_CHECK_AFTER_COMPOUNDS", 3)
    for _ in range(3):
        _found(source, "unknown place", store)
    # A query with a deadline cannot wait for the check.
    assert _may_find(source, "unknown place", store, deadline=1.0)
    assert (store.scans, len(compounds)) == (0, 3)

    _found(source, "unknown place", store)
    assert (store.scans, len(compounds)) == (1, 3)
    assert not _may_find(source, "unknown place", store, deadline=1.0)


def test_the_missing_names_do_not_keep_a_store_alive(source) -> None:
    store = _ListedStore(*WORDS)
    assert not _may_find(source, "unknown place", store)
    reference = weakref.ref(store)
    del store
    gc.collect()
    assert reference() is None


def _one_edit(text: str, alphabet: str) -> set[str]:
    edited = {
        text[:i] + char + text[i + removed :]
        for i, char, removed in product(range(len(text) + 1), [*alphabet, ""], (0, 1))
    }
    swaps = range(len(text) - 1)
    return edited | {text[:i] + text[i + 1] + text[i] + text[i + 2 :] for i in swaps}


@pytest.mark.parametrize("word", ["abcdefghij", "aabbaabbaa", "ab cd efgh"])
def test_lookup_finds_every_word_within_the_maximum_distance(word: str) -> None:
    """The skip relies on this, including for edits around the indexed prefix."""
    for length in (3, 6, 7, 8, 9, 10):
        term = word[:length].strip()
        index = SymSpellIndex(2, 7)
        index.load({term: 1})
        once = _one_edit(term, "ax ")
        for query in once | {twice for q in once for twice in _one_edit(q, "ax ")}:
            for limit in (1, 2):
                near = OSA.distance(query, term) <= limit
                for verbosity in (Verbosity.CLOSEST, Verbosity.ALL):
                    assert bool(index.lookup(query, verbosity, limit)) == near, (
                        query,
                        term,
                        limit,
                    )
