"""Compiled OutputSpec value object and apply-time runtime.

``OutputSpec`` is the frozen, validated representation of a ``default_to=``
chain plus its miss policy.

Public symbols
--------------
UNSET               — sentinel distinguishing "omitted" from explicit None
OutputTarget        — one link in an output chain (re-exported from name_grammar)
OutputSpec          — compiled chain + on_missing policy
parse_name_grammar  — parse a ``name[:<lang|kind>][:<script>]`` token (re-exported)
compile_output_spec — validate and compile a raw output spec
apply_output        — walk a chain and apply miss policy
apply_target        — read a single ``to=`` output and apply miss policy
resolved_entity     — the entity of a single lookup, or the lookup's error
apply_name          — resolve a name-kind target against entity.names (re-exported)
_validate_grammar_only — grammar-only validation (used by configure())
"""

from __future__ import annotations

import difflib
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from resolvekit.core.config import (
    UNSET,  # noqa: F401 — re-export; the api modules import UNSET from here
)
from resolvekit.core.errors import (
    OutputMissingError,
    UnknownCodeSystemError,
    UnknownOutputError,
    _ambiguous_error,
    _resolution_error,
)
from resolvekit.core.model.entity_attributes import (
    KNOWN_PIVOTS,
    is_fixed_output,
    read_output,
)
from resolvekit.core.model.name_grammar import (
    KNOWN_KINDS,  # noqa: F401 — re-export; tests import KNOWN_KINDS from here
    OutputTarget,
    apply_name,
    parse_name_grammar,
)
from resolvekit.core.model.result import ResolutionStatus

if TYPE_CHECKING:
    from resolvekit.core.model.entity import EntityRecord
    from resolvekit.core.model.result import ResolutionResult

# Miss-policy literal shared by OutputSpec and the compile/coerce helpers.
OnMissing = Literal["raise", "null", "auto"]


def _invalid_policy(name: str, value: object, choices: tuple[str, ...]) -> ValueError:
    """Build the error for a value outside a closed set of policy names."""
    matches = (
        difflib.get_close_matches(value, choices, n=1, cutoff=0.6)
        if isinstance(value, str)
        else []
    )
    hint = f"; did you mean {matches[0]!r}?" if matches else ""
    expected = ", ".join(map(repr, choices))
    return ValueError(
        f"{name}={value!r} is not valid; expected one of {expected}{hint}"
    )


def check_on_missing(on_missing: object) -> OnMissing:
    """Return *on_missing* as an ``OnMissing`` literal, or raise ``ValueError``."""
    if on_missing == "raise":
        return "raise"
    if on_missing == "null":
        return "null"
    if on_missing == "auto":
        return "auto"
    raise _invalid_policy("on_missing", on_missing, ("raise", "null", "auto"))


# ---------------------------------------------------------------------------
# OutputSpec dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OutputSpec:
    """A compiled, validated output chain plus its miss policy.

    Attributes:
        chain: Ordered sequence of targets; first non-miss value wins.
        on_missing: Miss policy — ``"raise"``, ``"null"``, or ``"auto"``
            (``"auto"`` = raise for scalar resolve/snap, null for bulk).
    """

    chain: tuple[OutputTarget, ...]
    on_missing: OnMissing


# ---------------------------------------------------------------------------
# compile_output_spec
# ---------------------------------------------------------------------------


def compile_output_spec(
    output: str | list[str],
    on_missing: str,
    *,
    known_systems: frozenset[str],
    known_attributes: Callable[[], frozenset[str]] = frozenset,
) -> OutputSpec:
    """Normalize, parse, classify, and validate a raw output spec.

    ``output`` is normalised to a list (single string → one-element list).
    Each token is classified as ``"computed"``, ``"code"``, or ``"name"``:

    - ``"name"`` or ``"name:..."`` tokens → ``parse_name_grammar``.
    - Token in ``KNOWN_PIVOTS`` → ``kind="computed"``.
    - Otherwise → ``kind="code"``, a code system or an attribute. A name in
      neither raises ``UnknownOutputError`` with did-you-mean.

    Args:
        output: One token or a list of tokens.
        on_missing: Miss policy string (``"raise"``, ``"null"``, or ``"auto"``).
        known_systems: Code systems available in the resolver scope.
        known_attributes: Returns the attribute names in the resolver scope.
            Called only for a name that is not a code system.

    Returns:
        A frozen ``OutputSpec``.

    Raises:
        UnknownOutputError: On bad name grammar, or a name that is neither a
            code system nor an attribute.
        TypeError: If a token is not a string.
        ValueError: If ``output`` is an empty list or ``on_missing`` is not a
            known policy.
    """
    policy = check_on_missing(on_missing)
    tokens: list[str] = [output] if isinstance(output, str) else list(output)
    targets: list[OutputTarget] = []
    if not tokens:
        raise ValueError("an output chain needs at least one name; got []")

    for raw in tokens:
        if not isinstance(raw, str):
            raise TypeError(f"output names must be strings; got {type(raw).__name__!r}")
        if raw == "name" or raw.startswith("name:"):
            targets.append(parse_name_grammar(raw))
        elif raw in KNOWN_PIVOTS:
            targets.append(OutputTarget(raw=raw, kind="computed"))
        else:
            if raw not in known_systems and raw not in (
                attributes := known_attributes()
            ):
                available = sorted(known_systems | attributes | KNOWN_PIVOTS)
                suggestions = difflib.get_close_matches(raw, available, n=3, cutoff=0.6)
                hint = (
                    f"did you mean: {suggestions}; available: {available}"
                    if suggestions
                    else f"available: {available}"
                )
                raise UnknownOutputError(raw, available, hint=hint)
            targets.append(OutputTarget(raw=raw, kind="code"))

    return OutputSpec(chain=tuple(targets), on_missing=policy)


# ---------------------------------------------------------------------------
# _validate_grammar_only
# ---------------------------------------------------------------------------


def _validate_grammar_only(output: str | list[str] | None) -> None:
    """Grammar-only validation for configure(): None → no-op; str → one token; list → each token.

    Raises ``UnknownOutputError`` on malformed ``name:`` grammar.  Does NOT
    check code systems (deferred to resolver build time).

    Args:
        output: The raw ``default_to=`` value passed to ``configure()``.

    Raises:
        UnknownOutputError: When a ``name:...`` token has invalid grammar.
    """
    if output is None:
        return
    tokens: list[str] = [output] if isinstance(output, str) else list(output)
    for raw in tokens:
        if raw == "name" or raw.startswith("name:"):
            # Will raise UnknownOutputError on bad grammar.
            parse_name_grammar(raw)
        # Non-name tokens: code-system check deferred — accept.


# ---------------------------------------------------------------------------
# Applying an output to an entity
# ---------------------------------------------------------------------------


def _is_missing(value: object) -> bool:
    return value is None or value == ""


def _apply_miss_policy(
    entity: EntityRecord, requested: str, on_missing: OnMissing, *, scalar: bool
) -> None:
    """Raise ``OutputMissingError`` if the policy asks for it, else return ``None``.

    ``"auto"`` raises for one value (*scalar*) and gives ``None`` for a bulk row.
    """
    if on_missing == "raise" or (on_missing == "auto" and scalar):
        raise OutputMissingError(
            entity_id=entity.entity_id,
            requested=requested,
            available_codes=sorted(entity.codes_dict),
        )


def apply_output(
    entity: EntityRecord,
    spec: OutputSpec,
    *,
    scalar: bool,
) -> str | None:
    """Return the first value in the chain that *entity* has, as text.

    Args:
        entity: The resolved entity to pivot.
        spec: Compiled output spec (chain + miss policy).
        scalar: True for single-row resolve/snap; False for bulk rows.

    Returns:
        The first chain value that is non-None and non-empty, or ``None``
        when the whole chain misses and the policy allows it.

    Raises:
        OutputMissingError: When the whole chain misses and the policy is
            ``"raise"``, or ``"auto"`` with ``scalar=True``.
    """
    for target in spec.chain:
        value = (
            apply_name(entity, target)
            if target.kind == "name"
            else read_output(entity, target.raw)
        )
        if not _is_missing(value):
            return str(value)
    return _apply_miss_policy(
        entity, spec.chain[-1].raw, spec.on_missing, scalar=scalar
    )


def apply_target(
    entity: EntityRecord,
    to: str | type[EntityRecord],
    *,
    on_missing: OnMissing = "auto",
    scalar: bool,
    known_systems: frozenset[str],
    known_attributes: Callable[[], frozenset[str]],
) -> object:
    """Return the value of a single ``to=`` output, in its stored type.

    Follows the same miss policy as :func:`apply_output`. The name is checked
    only when the entity lacks it.

    Args:
        entity: The resolved entity to pivot.
        to: One output name, or ``EntityRecord`` for the entity itself.
        on_missing: Miss policy.
        scalar: True for single-row resolve/snap; False for bulk rows.
        known_systems: Code systems available in the resolver scope.
        known_attributes: Returns the attribute names in the resolver scope.

    Raises:
        OutputMissingError: When the entity lacks the output and the policy is
            ``"raise"``, or ``"auto"`` with ``scalar=True``.
        UnknownCodeSystemError: When nothing loaded has an output of this name.
        UnknownOutputError: When ``to`` is a malformed name-grammar token.
        TypeError: When ``to`` is a list or other unsupported type.
    """
    value = read_output(entity, to)
    if not isinstance(to, str) or not _is_missing(value):
        return value
    if (
        not is_fixed_output(to)
        and to not in known_systems
        and to not in (attributes := known_attributes())
    ):
        raise UnknownCodeSystemError(
            to, sorted(known_systems | attributes | KNOWN_PIVOTS)
        )
    return _apply_miss_policy(entity, to, on_missing, scalar=scalar)


def resolved_entity(result: ResolutionResult) -> EntityRecord | None:
    """Return the entity that a single lookup found, for its output to be read.

    Returns:
        The entity, or ``None`` when nothing matched.

    Raises:
        AmbiguousResolutionError: When the result is ambiguous.
        ResolutionError: When the lookup failed, for example by timing out.
    """
    if result.is_resolved and result.entity is not None:
        return result.entity
    if result.is_ambiguous:
        raise _ambiguous_error(result)
    if result.status is ResolutionStatus.ERROR:
        raise _resolution_error(result.query_text or "", result)
    return None
