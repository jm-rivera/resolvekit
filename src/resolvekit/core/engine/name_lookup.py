"""Exact-name lookups shared by pack sources and automatic routing."""

from resolvekit.core.model import Query
from resolvekit.core.store import EntityStore
from resolvekit.core.util.normalization import TextNormalizer

_LEGACY_NORMALIZER = TextNormalizer()

# Text this short may be an ordinary word ("in", "no") or a cut-off code.
_SHORT_NAME_LENGTH = 3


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


def holds_exact_name(store: EntityStore, query: Query) -> bool:
    """Return whether *store* holds *query*, normalized for its pack, as a name.

    Up to three letters in lowercase or title case count only when the name
    comes from the caller's own data. Shipped abbreviations such as "IN" and
    "AUS" must not claim the words "in" and "Aus".
    """
    key = query.normalized.normalized
    if _is_short_word(query.raw_text):
        return bool(store.lookup_user_name_exact(key))
    if store.lookup_name_exact(key):
        return True
    legacy = legacy_name_key(query)
    return legacy is not None and bool(store.lookup_name_exact(legacy))


def _is_short_word(text: str) -> bool:
    letters = "".join(char for char in text if char.isalnum())
    return len(letters) <= _SHORT_NAME_LENGTH and (
        letters.islower() or (letters.istitle() and not letters.isupper())
    )
