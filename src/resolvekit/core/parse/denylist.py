"""Deny-list gate for the parse() hot path.

The curated list in ``deny_list.json`` covers two kinds of word:

1. Function words in several languages, such as "the", "de" and "et".
2. Common nouns that equal a place alias in another language. "island" matches
   "Island", the Danish, German and Norwegian name of Iceland.

``is_denied`` ignores case. ``gate_span`` runs it before the code-case gate and
lets all-capital ASCII text through. See the ``note`` field of ``deny_list.json``
before adding a term.
"""

from __future__ import annotations

import hashlib
import importlib.resources
import json


def _read_denylist() -> bytes:
    return (
        importlib.resources.files("resolvekit")
        .joinpath("_data/parse/deny_list.json")
        .read_bytes()
    )


def _load_deny_set() -> tuple[frozenset[str], str]:
    payload = _read_denylist()
    terms = json.loads(payload)["terms"]
    return frozenset(term.casefold() for term in terms), hashlib.sha256(
        payload
    ).hexdigest()


_DENY_SET, _DENYLIST_DIGEST = _load_deny_set()


def denylist_identity() -> str:
    """Verify the shipped rules against the bytes read at import."""
    if hashlib.sha256(_read_denylist()).hexdigest() != _DENYLIST_DIGEST:
        raise ValueError("Parse denylist changed since loading")
    return _DENYLIST_DIGEST


def is_denied(surface: str) -> bool:
    """Return True if *surface* matches a deny-listed word, ignoring case.

    Args:
        surface: Raw span surface from the automaton hit.

    Returns:
        True when the casefolded surface is in the deny set.
    """
    return surface.casefold() in _DENY_SET
