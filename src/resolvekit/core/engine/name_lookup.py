"""Exact-name lookups shared by pack sources, routing and result enrichment."""

import re
import unicodedata
from collections.abc import Iterator
from itertools import chain, pairwise, product

from rapidfuzz.distance import OSA

from resolvekit.core.model import CandidateSummary, Query
from resolvekit.core.store import EntityStore
from resolvekit.core.util.normalization import TextNormalizer

_LEGACY_NORMALIZER = TextNormalizer()

# Text this short may be an ordinary word ("in", "no") or a cut-off code.
_SHORT_NAME_LENGTH = 3

_WORD = re.compile(r"\S+")
_APOSTROPHES = ("'", "\N{RIGHT SINGLE QUOTATION MARK}")


def legacy_name_key(query: Query) -> str | None:
    """Return the key older packs stored for *query*, when it differs.

    Those packs kept punctuation in the casefolded alias key. Short text has no
    legacy key, because its punctuated forms collide with codes.
    """
    key = query.normalized.normalized
    if len(key) <= _SHORT_NAME_LENGTH:
        return None
    legacy = _LEGACY_NORMALIZER.normalize(query.raw_text)
    return legacy if legacy != key else None


def name_keys(query: Query) -> list[str]:
    """Return the keys under which packs may have stored the text of *query*."""
    key, legacy = query.normalized.normalized, legacy_name_key(query)
    return [key] if legacy is None else [key, legacy]


def holds_exact_name(store: EntityStore, query: Query) -> bool:
    """Return whether *store* holds *query*, normalized for its pack, as a name.

    Up to three letters in lowercase or title case count only when the name
    comes from the caller's own data. Shipped abbreviations such as "IN" and
    "AUS" must not claim the words "in" and "Aus".
    """
    key = query.normalized.normalized
    if is_short_word(query.raw_text):
        return bool(store.lookup_user_name_exact(key))
    return any(map(store.lookup_name_exact, name_keys(query)))


def has_user_alias_hit(candidate: CandidateSummary, store: EntityStore) -> bool:
    """Return whether *candidate* matched on an alias that is user data."""
    return any(
        e.matched_field == "name.alias"
        and e.matched_value is not None
        and candidate.entity_id in store.lookup_user_name_exact(e.matched_value)
        for e in candidate.top_evidence
    )


def without_replaced_names(
    text_norm: str, corrected: str, entity_ids: list[str], store: EntityStore
) -> list[str]:
    """Drop the entities that a correction finds by replacing another one's name.

    Words that are a name in *store*, alone or together, are not misspelt, so a
    correction may not change two or more of their letters: "republic of slovakia"
    does not become "republic of slovenia", nor "republic of north sudan"
    "republic of south sudan". One edit is accepted, because a typing error often
    gives another name: "central africa republic" is the Central African Republic.
    An entity that has the words as a name of its own is kept, and a name of up to
    three letters is not checked, because it may be cut off, as "Chi" is in
    "People's Republic of Chi". Only the longest names count: "guiné-bissau" does
    not name Guinea.

    Punctuation around the words does not hide a name, and neither does a
    different sign between them: "(niue)." is Niue and "guinea bissau" is
    Guinea-Bissau.

    A query of several words that is a name as a whole is not checked. An exact
    match answers it, unless the caller allows only other entities, and `snap()`
    then compares the match with the name itself.

    Args:
        text_norm: The query as typed, normalized.
        corrected: The corrected query.
        entity_ids: Entities found with *corrected*.
        store: Where the names are looked up.
    """
    # A correction of one edit changes no name by two.
    if not entity_ids or OSA.distance(text_norm, corrected, score_cutoff=1) <= 1:
        return entity_ids
    words = _word_positions(text_norm)
    kept = {
        " ".join(run)
        for run in _runs([corrected[i:j] for i, j in _word_positions(corrected)])
    }
    found: list[tuple[int, int]] = []
    for run in _runs(words):
        start, end = run[0][0], run[-1][1]
        if any(left <= start and end <= right for left, right in found):
            continue
        if len(run) == len(words) and " " in text_norm[start:end]:
            continue
        phrase = " ".join(text_norm[i:j] for i, j in run)
        if sum(j - i for i, j in run) <= _SHORT_NAME_LENGTH or _within_one_edit(
            phrase, kept
        ):
            continue
        for name in _spellings(text_norm, run):
            if owners := store.lookup_name_exact(name):
                found.append((start, end))
                entity_ids = [eid for eid in entity_ids if eid in owners]
                if not entity_ids:
                    return []
    return entity_ids


def _word_positions(text: str) -> list[tuple[int, int]]:
    """Return where each run of letters, marks and digits starts and ends."""
    letters = "".join(
        char if unicodedata.category(char)[0] in "LMN" else " " for char in text
    )
    return [match.span() for match in _WORD.finditer(letters)]


def _runs[T](words: list[T]) -> Iterator[list[T]]:
    """Yield every run of consecutive *words*, the longest first."""
    for size in range(len(words), 0, -1):
        for start in range(len(words) - size + 1):
            yield words[start : start + size]


def _within_one_edit(phrase: str, others: set[str]) -> bool:
    return phrase in others or any(
        abs(len(phrase) - len(other)) <= 1
        and OSA.distance(phrase, other, score_cutoff=1) <= 1
        for other in others
    )


def _spellings(text: str, run: list[tuple[int, int]]) -> list[str]:
    """Return the ways a store may write the words of *run*, as typed first."""
    start, end = run[0][0], run[-1][1]
    # With the punctuation that touches it, for names such as "washington, d.c.".
    before, after = (
        text[:start].rsplit(" ", maxsplit=1)[-1],
        text[end:].split(" ", maxsplit=1)[0],
    )
    spellings = [text[start:end], before + text[start:end] + after]
    gaps = [text[left[1] : right[0]] for left, right in pairwise(run)]
    for sign, apostrophe in product(" -", _APOSTROPHES):
        joints = [apostrophe if gap in _APOSTROPHES else sign for gap in gaps]
        words = [text[i:j] for i, j in run]
        spellings.append(
            "".join(chain.from_iterable(zip(words, [*joints, ""], strict=True)))
        )
    return list(dict.fromkeys(spellings))


def is_short_word(text: str) -> bool:
    """Whether *text* is up to three letters in lowercase or title case."""
    letters = "".join(char for char in text if char.isalnum())
    return len(letters) <= _SHORT_NAME_LENGTH and (
        letters.islower() or (letters.istitle() and not letters.isupper())
    )
