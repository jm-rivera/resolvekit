"""The rapidfuzz edit-distance comparer must match symspellpy's own OSA."""

import random
from enum import Enum

import pytest
from symspellpy import Verbosity
from symspellpy.editdistance import DistanceAlgorithm, EditDistance

from resolvekit.shared.sources.symspell_base import (
    SymSpellSource,
    _distance_comparer_options,
)

UNBOUNDED = 2**31 - 1  # What lookup_compound passes for its final distance.
MAX_DISTANCES = (-1, 0, 1, 2, 3, UNBOUNDED)

pytestmark = pytest.mark.skipif(
    not hasattr(DistanceAlgorithm, "USER_PROVIDED"),
    reason="this symspellpy takes no custom comparer",
)


def _mutate(rng: random.Random, text: str, alphabet: str) -> str:
    """Apply up to four inserts, deletes, substitutions or transpositions."""
    chars = list(text)
    for _ in range(rng.randint(0, 4)):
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


@pytest.mark.parametrize("alphabet", ["abc", "ab ", "aé 中\U0001f600"])
@pytest.mark.parametrize("max_length", [8, 90])
def test_matches_symspellpy_osa(alphabet: str, max_length: int) -> None:
    """Random pairs, near and far, agree at every bound SymSpell uses.

    Lengths above 64 cover rapidfuzz's separate multi-word implementation.
    """
    rng = random.Random(f"{alphabet}{max_length}")
    reference = EditDistance(DistanceAlgorithm.DAMERAU_OSA)
    comparer = _distance_comparer_options()["distance_comparer"]

    for i in range(3000 if max_length == 8 else 300):
        left = "".join(rng.choices(alphabet, k=rng.randint(0, max_length)))
        if i % 3:
            right = _mutate(rng, left, alphabet)
        else:
            right = "".join(rng.choices(alphabet, k=rng.randint(0, max_length)))
        for bound in MAX_DISTANCES:
            expected = reference.compare(left, right, bound)
            assert comparer.compare(left, right, bound) == expected, (
                left,
                right,
                bound,
            )


@pytest.mark.parametrize(
    ("left", "right"),
    [("", ""), ("", "ab"), ("ab", ""), (None, None), (None, "ab"), ("ab", None)],
)
@pytest.mark.parametrize("bound", MAX_DISTANCES)
def test_matches_symspellpy_osa_on_empty_and_none(
    left: str | None, right: str | None, bound: int
) -> None:
    reference = EditDistance(DistanceAlgorithm.DAMERAU_OSA)._distance_comparer
    comparer = _distance_comparer_options()["distance_comparer"]._distance_comparer

    assert comparer.distance(left, right, bound) == reference.distance(
        left, right, bound
    )


def _source(tmp_path, monkeypatch) -> SymSpellSource:
    monkeypatch.setattr(
        "resolvekit.shared.sources.symspell_base.get_cache_dir",
        lambda: tmp_path / "cache",
    )
    monkeypatch.setattr(
        "resolvekit.shared.sources._symspell_cache._key_path",
        lambda: tmp_path / "local-state" / "cache-key",
    )
    dictionary = tmp_path / "dict.txt"
    dictionary.write_text("france\t100\nunited\t90\nkingdom\t80\n")
    return SymSpellSource(
        name="comparer",
        domain="x",
        dictionary_path=str(dictionary),
        use_compiled_cache=True,
    )


def test_text_built_and_cached_indexes_both_use_the_comparer(
    tmp_path, monkeypatch
) -> None:
    built = _source(tmp_path, monkeypatch)
    built.warm()
    monkeypatch.setattr(
        SymSpellSource,
        "_load_dictionary_from_path",
        lambda *_: pytest.fail("expected the compiled cache to be used"),
    )
    cached = _source(tmp_path, monkeypatch)
    cached.warm()

    for source in (built, cached):
        index = source._sym_spell
        assert index is not None
        assert index.distance_comparer._algorithm is DistanceAlgorithm.USER_PROVIDED
        [word] = index.lookup("farnce", Verbosity.CLOSEST, max_edit_distance=2)
        assert (word.term, word.distance) == ("france", 1)
        [phrase] = index.lookup_compound("untied kingdm", max_edit_distance=2)
        assert (phrase.term, phrase.distance) == ("united kingdom", 2)


def test_symspellpy_without_custom_comparers_keeps_its_default(monkeypatch) -> None:
    """symspellpy 6.7.7 has no USER_PROVIDED and no constructor argument."""

    class OldDistanceAlgorithm(Enum):
        DAMERAU_OSA_FAST = 3

    monkeypatch.setattr(
        "symspellpy.editdistance.DistanceAlgorithm", OldDistanceAlgorithm
    )

    assert _distance_comparer_options() == {}
