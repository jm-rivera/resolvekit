"""Deny-list gate for the parse() hot path.

Loads a curated set of terms that should never resolve to an entity, regardless
of how the automaton matched them.  The list covers two categories:

1. **Multi-language function words / conjunctions** — stopwords like "the", "de",
   "et" that carry no entity meaning in any context.
2. **Common-noun surfaces that collide with foreign-language place aliases** —
   e.g. "island"/"islands" match Iceland's Danish/German/Norwegian alias "Island"
   (ISO3166 country/ISL) at high confidence, even in sentences where no country is
   intended.  The long-term fix is alias-language / name_kind labeling in the data;
   the deny-list is the precision lever until that data exists.

The set is loaded ONCE at module import into a module-level frozenset constant.

Why not ``functools.cache``?  ``@cache`` memoizes per argument — calling
``is_denied("the")`` a million times in a long-running process would accumulate
one entry per distinct surface, growing unbounded.  The frozenset lookup is O(1)
and requires no per-call allocation.

The deny-list runs BEFORE the case channel in ``gate_span``.  Casefolded matching
means a term in the list blocks ALL casings, so the list must NEVER contain a term
whose UPPERCASE form is a wanted ISO code or org acronym — see the ``note`` field
in ``deny_list.json`` for the full invariant.
"""

from __future__ import annotations

import hashlib
import importlib.resources
import json

# ---------------------------------------------------------------------------
# Module-level constant — loaded once at import, never mutated.
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Public predicate
# ---------------------------------------------------------------------------


def is_denied(surface: str) -> bool:
    """Return True if *surface* matches a deny-listed stopword.

    Matching is casefolded so ``"The"``, ``"THE"``, and ``"the"`` all match
    the deny-listed term ``"the"``.  Returns False for any surface not in the
    curated list, including legitimate entity names and ISO codes.

    Args:
        surface: Raw span surface from the automaton hit.

    Returns:
        True when the casefolded surface is in the deny set.
    """
    return surface.casefold() in _DENY_SET
