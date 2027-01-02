"""Literal code keys shared by resolution and catalogue linking."""

from __future__ import annotations

import time
from collections.abc import Callable


def check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError("resolution deadline exceeded")


# ISO 3166-1 takes its numeric codes from M.49. Both are written "004" and, in a file
# that a spreadsheet saved, "4".
THREE_DIGIT_SYSTEMS = frozenset({"iso_numeric", "m49"})


def iso_numeric_lookup_value(value: str) -> str:
    return (value.lstrip("0") or "0") if value.isascii() and value.isdigit() else value


def padded_cik(system: str, key: str) -> str | None:
    """Return the ten-digit filing form of a short numeric ``sec:cik`` key."""
    if system == "sec:cik" and len(key) < 10 and key.isascii() and key.isdigit():
        return key.zfill(10)
    return None


def code_spellings(system: str, key: str) -> tuple[str, ...]:
    """Return the values that write the same code as *key*, the shortest first."""
    if not (key.isascii() and key.isdigit()):
        return (key,)
    if system in THREE_DIGIT_SYSTEMS:
        short = iso_numeric_lookup_value(key)
        return tuple(dict.fromkeys((short, short.zfill(3), key)))
    if system == "sec:cik":
        short = key.lstrip("0") or "0"
        return tuple(dict.fromkeys((short, short.zfill(10), key)))
    return (key,)


def lookup_exact_code(
    system: str,
    value: str,
    *,
    normalize: Callable[[str, str], str],
    lookup: Callable[[str, str], list[str]],
    deadline: float | None = None,
    pad: bool = True,
) -> tuple[str, list[str]]:
    """Return the normalized value and distinct IDs in one catalogue.

    With ``pad=False`` a short ``sec:cik`` key is looked up only as given,
    without the ten-digit fallback.
    """
    check_deadline(deadline)
    normalized = normalize(system, value)
    if not normalized:
        return normalized, []
    keys = (normalized,)
    if system in THREE_DIGIT_SYSTEMS:
        keys = code_spellings(system, normalized)
    matches: dict[str, None] = {}
    for key in keys:
        check_deadline(deadline)
        matches.update(dict.fromkeys(lookup(system, key)))
        check_deadline(deadline)
    # A stored short CIK stays authoritative. The padded form is a fallback.
    if pad and not matches and (padded := padded_cik(system, normalized)):
        matches.update(dict.fromkeys(lookup(system, padded)))
        check_deadline(deadline)
    return normalized, list(matches)
