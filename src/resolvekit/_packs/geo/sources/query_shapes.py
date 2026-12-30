"""Helpers for classifying geo query text shapes."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from resolvekit._core.store import EntityStore

_WIKIDATA_PREFIX_PATTERN = re.compile(r"^wikidata:(q\d+)$", re.IGNORECASE)
_WIKIDATA_QID_PATTERN = re.compile(r"^q\d+$", re.IGNORECASE)
_SHORT_ALPHA_CODE_PATTERN = re.compile(r"^[a-z]{2,3}$")
SUBDIVISION_PATTERN = re.compile(r"^[A-Za-z]{2}-[A-Za-z0-9]{1,3}$")
_ISO_NUMERIC_PATTERN = re.compile(r"^\d{3}$")
_REP_WORD_PATTERN = re.compile(r"\brep\b", re.IGNORECASE)


def wikidata_lookup_values(raw_text: str, normalized_text: str) -> tuple[str, ...]:
    """Return normalized lookup values for wikidata-like queries."""
    raw = raw_text.strip()
    normalized = normalized_text.strip().lower()
    if not raw or not normalized:
        return ()

    qid_value: str | None = None
    if match := _WIKIDATA_PREFIX_PATTERN.fullmatch(normalized):
        qid_value = match.group(1).lower()
    elif _WIKIDATA_QID_PATTERN.fullmatch(normalized):
        qid_value = normalized

    if qid_value is None:
        return ()

    values = [qid_value]
    if len(qid_value) > 1:
        values.append(qid_value[1:])
    return tuple(dict.fromkeys(values))


def is_geo_code_like_query(raw_text: str, normalized_text: str) -> bool:
    """Return True for code-like query shapes that should bypass broad text search."""
    raw = raw_text.strip()
    normalized = normalized_text.strip().lower()
    if not raw or not normalized:
        return False

    no_spaces = " " not in normalized
    return bool(
        wikidata_lookup_values(raw, normalized)
        or ("/" in normalized and no_spaces)
        or (":" in normalized and no_spaces)
        or _SHORT_ALPHA_CODE_PATTERN.fullmatch(normalized)
        or _ISO_NUMERIC_PATTERN.fullmatch(normalized)
    )


def has_rep_word(text: str) -> bool:
    """Return True when *text* has other words besides "Rep", as in "MALI REP"."""
    return " " in text.strip() and _REP_WORD_PATTERN.search(text) is not None


def is_subdivision_code_query(normalized_text: str, store: EntityStore) -> bool:
    """Return True when the text should be read as an ISO 3166-2 code.

    The shape (two letters, a hyphen, one to three alphanumerics) also fits
    hyphenated place names such as "Ha-Noi" or "Al-Kut". The text counts as a
    code only when an ``iso3166_2`` lookup hits, in any casing. Lookup values
    match those ``GeoExactCodeSource`` tries.
    Fuzzy retrieval skips every text of this shape, so a code the loaded
    data lacks ("us-ca" with only countries loaded) cannot fuzzy-match a
    country.
    """
    normalized = normalized_text.strip().lower()
    if not SUBDIVISION_PATTERN.fullmatch(normalized):
        return False
    return any(
        store.lookup_code("iso3166_2", value)
        for value in (normalized, normalized.upper())
    )
