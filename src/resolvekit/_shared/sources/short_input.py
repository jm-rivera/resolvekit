"""Checks for query text that is too short or too noisy to name an entity."""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit._core.explain.helpers import emit_candidate_evidence

if TYPE_CHECKING:
    from resolvekit._core.model import GenerationContext

# Longest run of letters read as noise once punctuation is stripped from it.
_MAX_NOISE_LETTERS = 3

_PUNCTUATION = frozenset("#/\\-_.,;:!?*|()[]{}'\"`")

# Missing-value markers of spreadsheets and dataframes. Compared casefolded.
# "NA" is also the ISO code of Namibia, but in tables it nearly always means
# "not available".
_DEGENERATE_TOKENS = frozenset(
    {
        "na",
        "n/a",
        "n.a.",
        "n.a",
        "n/k",
        "null",
        "none",
        "nan",
        "nil",
        "tbd",
        "tba",
        "unknown",
        "<null>",
        "#n/a",
        "?",
        "-",
        "--",
        "---",
        ".",
    }
)


def is_degenerate_token(text: str) -> bool:
    """Return True for known missing-value markers (``NA``, ``#N/A``, ``--`` …).

    Ignores case and surrounding whitespace. Other punctuation counts, so
    ``#N/A`` matches the ``#n/a`` entry.
    """
    return text.strip().casefold() in _DEGENERATE_TOKENS


def is_single_letter(text: str) -> bool:
    """Return True for one ASCII letter in either case."""
    raw = text.strip()
    return len(raw) == 1 and raw.isascii() and raw.isalpha()


def is_punctuation_noise(text: str) -> bool:
    """Return True for short tokens dominated by punctuation or symbols.

    True if stripping spreadsheet punctuation leaves nothing, or leaves at most
    ``_MAX_NOISE_LETTERS`` letters where some punctuation was removed. Dotted
    initialisms such as ``U.S.A.`` count as noise too. A script without capitals, such
    as Chinese or Arabic, writes whole names in so few letters.
    """
    stripped = text
    for ch in _PUNCTUATION.intersection(text):
        stripped = stripped.replace(ch, "")
    stripped = stripped.strip()
    if not stripped:
        return True
    if stripped == text.strip():
        return False
    return (
        len(stripped) <= _MAX_NOISE_LETTERS
        and stripped.isalpha()
        and stripped.lower() != stripped.upper()
    )


def emit_short_input(ctx: GenerationContext, source_name: str) -> None:
    """Record that a source skips the text as a missing value or as too short."""
    emit_candidate_evidence(
        ctx.trace, source_name, (), query=ctx.text_norm, reason="short_input"
    )
