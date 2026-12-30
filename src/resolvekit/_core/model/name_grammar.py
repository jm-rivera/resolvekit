"""Name-grammar primitives for the ``name[:<lang|kind>][:<script>]`` selector.

These helpers are used by both ``read_output`` (model layer, one output) and
``apply_output`` (api layer, compiled ``OutputSpec`` chain). Keeping them in the model layer
avoids an import from model to api.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from resolvekit._core.errors import UnknownOutputError

if TYPE_CHECKING:
    from resolvekit._core.model.entity import EntityRecord

KNOWN_KINDS: frozenset[str] = frozenset(
    {"canonical", "alias", "endonym", "exonym", "acronym"}
)

# ``abbr`` is a data-side synonym for ``acronym``; fold before the kind test.
_KIND_ALIASES: dict[str, str] = {"abbr": "acronym"}

# ISO 639-1 two-letter or ISO 639-2 three-letter lowercase codes only.
# Whitespace, locale tags (en-US), and other non-alpha segments are rejected.
_LANG_RE = re.compile(r"^[a-z]{2,3}$")
# "fr-FR", "zh-Hans", "zh_Hant_TW" and "EN", as browsers and operating systems give.
_LOCALE_RE = re.compile(
    r"(?P<lang>[a-z]{2,3})(?:[-_](?P<script>[a-z]{4}))?(?:[-_][a-z0-9]{2,8})*",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class OutputTarget:
    """One link in an output chain: a computed pivot, code system, or name selector.

    Attributes:
        raw: Original token string, preserved for error messages.
        kind: Routing category, ``"computed"`` (KNOWN_PIVOTS), ``"code"``
            (a code system or an attribute), or ``"name"`` (name-grammar selector).
        name_lang: ISO 639-1 language code when kind is ``"name"``.
        name_kind: One of ``KNOWN_KINDS`` when kind is ``"name"``.
        name_script: ISO 15924 script code (best-effort) when kind is ``"name"``.
    """

    raw: str
    kind: Literal["computed", "code", "name"]
    name_lang: str | None = None
    name_kind: str | None = None
    name_script: str | None = None


def parse_name_grammar(token: str) -> OutputTarget:
    """Parse a ``name[:<lang|kind>][:<script>]`` token into a name OutputTarget.

    Middle-token disambiguation (kind wins): if the middle segment is in
    ``KNOWN_KINDS``, with ``abbr`` read as ``acronym``, it selects a kind.
    Otherwise it must be a language code matching ``^[a-z]{2,3}$``.

    Args:
        token: A raw token starting with ``"name"`` (e.g. ``"name"``,
            ``"name:fr"``, ``"name:acronym"``, ``"name:zh:Hant"``).

    Returns:
        An ``OutputTarget`` with ``kind="name"`` (or ``kind="computed"`` for
        the bare ``"name"`` terminal, which routes via ``dispatch_pivot``).

    Raises:
        UnknownOutputError: When the token starts with ``"name:"`` but the
            grammar is malformed (e.g. empty segment, too many parts, invalid
            language code shape).
    """
    if token == "name":
        # Bare ``name`` is a computed output and never misses.
        return OutputTarget(raw=token, kind="computed")

    if not token.startswith("name:"):
        raise UnknownOutputError(
            token,
            [],
            hint="name grammar: 'name', 'name:<lang|kind>', 'name:<lang|kind>:<script>'",
        )

    parts = token.split(":")
    # parts[0] == "name", parts[1] == middle segment, parts[2] == optional script
    if len(parts) < 2 or parts[1] == "" or len(parts) > 3:
        _raise_bad_name_grammar(token)

    middle = parts[1]
    script = parts[2] if len(parts) == 3 else None
    if script == "":
        _raise_bad_name_grammar(token)

    folded = _KIND_ALIASES.get(middle, middle)
    if folded in KNOWN_KINDS:
        return OutputTarget(
            raw=token, kind="name", name_kind=folded, name_script=script
        )

    # Other shapes, such as 'name: en' or 'name:en-US', match no stored
    # language code.
    if not _LANG_RE.match(middle):
        locale = _LOCALE_RE.fullmatch(middle)
        if locale is None:
            hint = (
                f"invalid language code {middle!r} in {token!r}; "
                f"language must be a 2-3 letter ISO 639-1/2 code"
                f" (e.g. 'en', 'fr', 'zho'),"
                f" or use a kind selector: {sorted(KNOWN_KINDS)}"
            )
        else:
            name = f"name:{locale['lang'].lower()}"
            hint = f"use {name!r}, with an ISO 639 language code in small letters"
            if locale["script"]:
                scripted = f"{name}:{locale['script'].title()}"
                hint += f", or {scripted!r} for a name stored with that script"
        raise UnknownOutputError(token, sorted(KNOWN_KINDS), hint=hint)

    return OutputTarget(raw=token, kind="name", name_lang=middle, name_script=script)


def _raise_bad_name_grammar(token: str) -> None:
    """Raise ``UnknownOutputError`` for a malformed name-grammar token."""
    raise UnknownOutputError(
        token,
        sorted(KNOWN_KINDS),
        hint=(
            f"malformed name selector {token!r}; "
            f"valid kinds: {sorted(KNOWN_KINDS)}; "
            f"expected 'name', 'name:<lang|kind>', or 'name:<lang|kind>:<script>'"
        ),
    )


def apply_name(entity: EntityRecord, target: OutputTarget) -> str | None:
    """Resolve a name-kind OutputTarget against entity.names.

    Filters ``entity.names`` to records matching the target's lang, kind, and
    script (each filter applied only when the corresponding field is set).
    The canonical name or, for a language, its preferred name comes first. Without a
    preferred one, a language gives the name that is shown for the entity if it has
    that, and an acronym last. Declaration order decides the rest. Empty values are
    skipped.

    ``None`` return means the entity has no matching name (a miss); the caller
    treats this as ``_MISS`` for chain-walk purposes or returns ``None`` for
    per-entity absence.

    Args:
        entity: The resolved entity.
        target: A name-kind ``OutputTarget`` (``kind == "name"``).

    Returns:
        The first matching name value, or ``None`` on miss.
    """
    candidates = [
        (i, nr)
        for i, nr in enumerate(entity.names)
        if (
            nr.value
            and (target.name_lang is None or nr.lang == target.name_lang)
            and (
                target.name_kind is None
                or _KIND_ALIASES.get(nr.kind, nr.kind) == target.name_kind
            )
            and (target.name_script is None or nr.script == target.name_script)
        )
    ]
    if not candidates:
        return None
    # The mark says which name is preferred in its language.
    candidates.sort(
        key=lambda pair: (
            not pair[1].is_preferred
            or (target.name_lang is None and pair[1].kind != "canonical"),
            target.name_lang is not None and pair[1].value != entity.canonical_name,
            target.name_kind is None
            and _KIND_ALIASES.get(pair[1].kind, pair[1].kind) == "acronym",
            pair[0],
        )
    )
    return candidates[0][1].value
