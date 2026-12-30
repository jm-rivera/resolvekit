"""Gates that stop geo sources from resolving degenerate inputs.

Inputs such as "us", "i", "NULL", "#N/A" and "NA" should not give a confident
country. A short alpha input is read as a country code only when typed in
uppercase ASCII, or when ``ResolutionContext.entity_types`` asks for a geo type.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit._core.model.query import _SpanContext
from resolvekit._shared.sources import short_input

if TYPE_CHECKING:
    from resolvekit._core.model import GenerationContext, ResolutionContext


# Geo entity types that signal the caller explicitly wants a country/region
# match. When any of these appear in ``ResolutionContext.entity_types``, the
# short-input gates are bypassed (single letters and lowercase short alpha
# inputs are allowed to resolve via codes/aliases).
_GEO_CODE_CONTEXT_TYPES = frozenset(
    {
        "geo.country",
        "geo.dependency",
        "geo.region",
        "geo.subregion",
        "geo.subdivision",
        "geo.continent",
        "geo.continental_union",
    }
)

# Longest text that is read as a country code.
_SHORT_ALPHA_MAX_LEN = 3


def has_geo_code_context(context: ResolutionContext) -> bool:
    """True when the caller wants a geo type, or ``parse()`` found a name of one."""
    types = context.entity_types
    if isinstance(context, _SpanContext):
        types = context.detected_types
    if not types:
        return False
    return bool(types & _GEO_CODE_CONTEXT_TYPES)


def short_alpha_code_allowed(raw_text: str) -> bool:
    """Return False when ``raw_text`` is a short lowercase / mixed-case
    alpha input that should not auto-resolve as a country code.

    True (allowed) for:
      - empty strings (caller will already short-circuit)
      - any input longer than 3 characters
      - non-alphabetic short inputs (numeric, with punctuation, etc.)
      - all-uppercase ASCII letter inputs (e.g. "US", "GBR")

    False (suppress) for:
      - lowercase or mixed-case short alpha (``us``, ``Na``, ``it``, ``cd``)
    """
    raw = raw_text.strip()
    if not raw or len(raw) > _SHORT_ALPHA_MAX_LEN:
        return True
    if not raw.isascii() or not raw.isalpha():
        return True
    return raw.isupper()


def is_dotted_initialism(normalized_text: str) -> bool:
    """Return True for period-delimited letter initialisms (``U.S.A.``, ``U.K.``).

    Shape: one or more single letters, each separated and/or trailed by
    periods, with no other punctuation (``u.s.a.``, ``u.s.a``, ``u.k.``,
    ``d.c.``). These are conventional abbreviations that alias real geo
    entities, so they must not be treated as missing-value noise.

    Null markers are excluded because they either carry non-period
    punctuation (``#n/a``, ``n/a`` use ``#``/``/``) or have no letters at
    all (``.``, ``--``, ``?``).
    """
    raw = normalized_text.strip()
    if "." not in raw:
        return False
    segments = raw.split(".")
    has_letter = False
    for segment in segments:
        if not segment:
            continue  # interior/trailing separator
        if len(segment) != 1 or not segment.isascii() or not segment.isalpha():
            return False
        has_letter = True
    return has_letter


def is_punctuation_noise(normalized_text: str) -> bool:
    """Return True for punctuation noise that is not a dotted initialism.

    ``U.S.A.`` and ``U.K.`` are aliases of geo entities, so geo sources keep them.
    """
    if is_dotted_initialism(normalized_text):
        return False
    return short_input.is_punctuation_noise(normalized_text)


def short_input_blocked(
    raw_text: str, normalized_text: str, context: ResolutionContext
) -> bool:
    """Combined short-input gate used by every geo source.

    Returns True when the source should suppress itself entirely. False when
    the source should run as normal. A source that the gate stops calls
    ``stops_source()``, which records it.

    Precedence (earlier checks win):
      1. Degenerate missing-value markers (``NA``, ``#N/A``, ``--``, …), blocked
         even with a geo entity-type hint; they never represent real geo entities.
      2. Single lowercase letter, blocked even with a hint.  A bare ``"i"`` or
         ``"a"`` is too ambiguous regardless of caller intent.  Uppercase single
         letters (``"I"``, ``"A"``) remain admitted under a hint because they are
         the conventional ITU/UIC casing for those codes.
      3. Geo entity-type hint present. Admits inputs of 2 characters or more,
         including lowercase ISO codes like ``"us"``.
      4. Short lowercase or mixed-case alpha, blocked without a hint.
      5. Punctuation-noise tokens.
    """
    if short_input.is_degenerate_token(raw_text):
        return True
    if short_input.is_single_letter(raw_text) and raw_text.strip().islower():
        return True
    if has_geo_code_context(context):
        return False
    if not short_alpha_code_allowed(raw_text):
        return True
    if short_input.is_single_letter(raw_text):
        return True
    return is_punctuation_noise(normalized_text)


def stops_source(ctx: GenerationContext, source_name: str) -> bool:
    """Whether the gate stops a source, which the trace then says."""
    if not short_input_blocked(ctx.query.raw_text, ctx.text_norm, ctx.context):
        return False
    short_input.emit_short_input(ctx, source_name)
    return True
