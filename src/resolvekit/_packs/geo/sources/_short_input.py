"""Gates that stop geo sources from resolving degenerate inputs.

Inputs such as "us", "i", "NULL", "#N/A" and "NA" should not give a confident
country. A short alpha input is read as a country code only when typed in
uppercase ASCII, or when ``ResolutionContext.entity_types`` asks for a geo type.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit._core.explain.helpers import emit_candidate_evidence
from resolvekit._core.linking.containment import COUNTRY_TYPE
from resolvekit._core.model.query import _SpanContext
from resolvekit._core.util.iso_codes import FORMER_ISO3
from resolvekit._core.util.sentinel import DEFAULT_BLOCKLIST
from resolvekit._shared.sources import short_input

if TYPE_CHECKING:
    from resolvekit._core.model import GenerationContext, ResolutionContext
    from resolvekit._core.store import EntityStore

# Code system of the International Olympic Committee.
OLYMPIC_SYSTEM = "ioccountrycode"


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


def is_code_of_another_place(text_norm: str, store: EntityStore) -> bool:
    """Whether an Olympic code is also a code that others use for another place.

    "BUR" is Burkina Faso's Olympic code and was Burma's ISO code. "CHI" is Chile's,
    and the World Bank's code for the Channel Islands. ISO codes in force keep their
    meaning.
    """
    if not store.lookup_code(OLYMPIC_SYSTEM, text_norm) or store.lookup_code(
        "iso3", text_norm
    ):
        return False
    code = text_norm.upper()
    if code in FORMER_ISO3:
        return True
    # Most texts do not get here, so they do not load the group files.
    from resolvekit._core.groups import shipped_groups

    return shipped_groups().own_line(code) is not None


def names_owner_by_olympic_code(
    entity_id: str, text_norm: str, store: EntityStore
) -> bool:
    """Whether a bundled name of an entity only repeats such an Olympic code of it.

    A name that the caller gave to the entity keeps its meaning.
    """
    return (
        is_code_of_another_place(text_norm, store)
        and entity_id in store.lookup_code(OLYMPIC_SYSTEM, text_norm)
        and entity_id not in store.lookup_user_name_exact(text_norm)
    )


def _is_country_as_written(ctx: GenerationContext) -> bool:
    """Whether a country has the text as a name with one capital, such as "Lao"."""
    text = ctx.query.raw_text.strip()
    if not text.istitle() or text.isupper():
        return False
    owners = ctx.store.lookup_name_exact(ctx.text_norm)
    return any(
        entity.entity_type == COUNTRY_TYPE
        and any(name.value == text for name in entity.names)
        for entity in ctx.store.bulk_get_entities(owners).values()
    )


def stops_exact_source(ctx: GenerationContext, source_name: str) -> bool:
    """Whether the gate stops a source of stored codes or names.

    The trace then says so. A blocklisted text such as "None" gets here if the caller
    has a record with that name.
    """
    if not short_input_blocked(ctx.query.raw_text, ctx.text_norm, ctx.context):
        return False
    if DEFAULT_BLOCKLIST.is_blocked(
        ctx.query.raw_text
    ) and ctx.store.lookup_user_name_exact(ctx.text_norm):
        return False
    if _is_country_as_written(ctx):
        return False
    short_input.emit_short_input(ctx, source_name)
    return True


def stops_source(ctx: GenerationContext, source_name: str) -> bool:
    """Whether the gate stops a source of similar names, which the trace then says.

    Exact matches leave out what the bundled data says about an Olympic code that
    others use. A similar name is no better evidence, so these sources stop.
    """
    if is_code_of_another_place(ctx.text_norm, ctx.store):
        emit_candidate_evidence(
            ctx.trace,
            source_name,
            (),
            query=ctx.text_norm,
            reason="code_elsewhere",
            note=f"{ctx.query.raw_text!r} is an Olympic code that others use for "
            f"another place, so it needs from_system={OLYMPIC_SYSTEM!r}.",
        )
        return True
    return stops_exact_source(ctx, source_name)
