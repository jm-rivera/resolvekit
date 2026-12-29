"""Compiled OutputSpec value object and apply-time runtime.

``OutputSpec`` is the frozen, validated representation of an output chain plus
its miss policy.

Public symbols
--------------
UNSET               — sentinel distinguishing "omitted" from explicit None
OutputTarget        — one link in an output chain (re-exported from name_grammar)
OutputSpec          — compiled chain + on_no_value policy
parse_name_grammar  — parse a ``name[:<lang|kind>][:<script>]`` token (re-exported)
check_output_name   — reject a name that nothing loaded has
compile_output_spec — validate and compile a raw output spec
read_chain          — walk a chain
read_target         — read a single ``to=`` output
apply_output        — walk a chain for one lookup and apply its policy
apply_target        — read a single ``to=`` output for one lookup
missing_output      — the error for an entity without the output
resolved_entity     — the entity of a single lookup, or the lookup's error
apply_name          — resolve a name-kind target against entity.names (re-exported)
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from resolvekit.core.api.policies import ViewOnNoValue, check_policy
from resolvekit.core.config import (
    UNSET,  # noqa: F401 — re-export; the api modules import UNSET from here
)
from resolvekit.core.errors import (
    OutputMissingError,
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

# ---------------------------------------------------------------------------
# OutputSpec dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OutputSpec:
    """A compiled, validated output chain plus its miss policy.

    Attributes:
        chain: Ordered sequence of targets; first non-miss value wins.
        on_no_value: What to do when the entity has none of them. ``"auto"``
            raises for one value and warns for bulk.
    """

    chain: tuple[OutputTarget, ...]
    on_no_value: ViewOnNoValue


# ---------------------------------------------------------------------------
# compile_output_spec
# ---------------------------------------------------------------------------


def check_output_name(
    name: str,
    *,
    known_names: frozenset[str],
    known_attributes: Callable[[], frozenset[str]],
) -> None:
    """Raise if *name* is neither a fixed output nor a name in the loaded data.

    Args:
        name: One output name. The grammar of a ``name:`` token is not checked.
        known_names: Code systems and declared columns in the resolver scope.
        known_attributes: Returns the attribute names in the resolver scope.
            Called only for a name that is not in *known_names*.

    Raises:
        UnknownOutputError: When nothing loaded has an output of this name.
    """
    if is_fixed_output(name) or name in known_names:
        return
    if name not in (attributes := known_attributes()):
        raise UnknownOutputError(name, sorted(known_names | attributes | KNOWN_PIVOTS))


def list_output_error(name: str) -> UnknownOutputError:
    """Build the error for an output that is a list, where one value is needed."""
    return UnknownOutputError(name, [], hint=f"{name!r} is a list, not one value")


def compile_output_spec(
    output: str | list[str],
    on_no_value: str,
    *,
    known_names: frozenset[str],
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
        on_no_value: ``"raise"``, ``"null"`` or ``"auto"``.
        known_names: See :func:`check_output_name`.
        known_attributes: See :func:`check_output_name`.

    Returns:
        A frozen ``OutputSpec``.

    Raises:
        UnknownOutputError: On bad name grammar, or a name that is neither a
            code system nor an attribute.
        TypeError: If ``output`` is neither a string nor a list, or a token is
            not a string.
        ValueError: If ``output`` is an empty list or ``on_no_value`` is not a
            known policy.
    """
    check_policy("on_no_value", on_no_value, ViewOnNoValue)
    if not isinstance(output, Iterable):
        raise TypeError(
            f"an output must be a string or a list of strings; got {type(output).__name__}"
        )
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
            check_output_name(
                raw, known_names=known_names, known_attributes=known_attributes
            )
            targets.append(OutputTarget(raw=raw, kind="code"))

    return OutputSpec(
        chain=tuple(targets), on_no_value=cast(ViewOnNoValue, on_no_value)
    )


# ---------------------------------------------------------------------------
# Applying an output to an entity
# ---------------------------------------------------------------------------


def missing_output(
    entity: EntityRecord, target: OutputSpec | str
) -> OutputMissingError:
    """Build the error for an entity that lacks an output."""
    return OutputMissingError(
        entity_id=entity.entity_id,
        requested=target if isinstance(target, str) else target.chain[-1].raw,
        available_codes=sorted(entity.codes_dict),
    )


def read_chain(entity: EntityRecord, spec: OutputSpec) -> str | None:
    """Return the first value in the chain that *entity* has, as text.

    An empty string counts as no value.
    """
    for target in spec.chain:
        value = (
            apply_name(entity, target)
            if target.kind == "name"
            else read_output(entity, target.raw)
        )
        if value is not None and value != "":
            return str(value)
    return None


def read_target(entity: EntityRecord, to: str | type[EntityRecord]) -> object:
    """Return the value of a single ``to=`` output, in its stored type, or ``None``.

    An empty string counts as no value.

    Args:
        entity: The entity to read.
        to: One output name that was checked before the lookup, or ``EntityRecord``
            for the entity itself.
    """
    value = read_output(entity, to)
    return None if value == "" else value


def apply_output(entity: EntityRecord, spec: OutputSpec) -> str | None:
    """Return the output of one entity, following the policy of *spec*.

    Raises:
        OutputMissingError: When the entity has no value for the whole chain, unless
            the policy is ``"null"``.
    """
    value = read_chain(entity, spec)
    if value is None and spec.on_no_value != "null":
        raise missing_output(entity, spec)
    return value


def apply_target(entity: EntityRecord, to: str | type[EntityRecord]) -> object:
    """Return a single ``to=`` output of one entity. See :func:`read_target`.

    Raises:
        OutputMissingError: When the entity lacks the output.
    """
    value = read_target(entity, to)
    if value is None and isinstance(to, str):
        raise missing_output(entity, to)
    return value


def resolved_entity(result: ResolutionResult) -> EntityRecord | None:
    """Return the entity that a single lookup found, for its output to be read.

    Returns:
        The entity, or ``None`` when nothing matched.

    Raises:
        AmbiguousResolutionError: When the result is ambiguous.
        ResolutionError: When the lookup failed. Running out of time raises
            ``ResolutionTimeoutError``.
    """
    if result.is_resolved and result.entity is not None:
        return result.entity
    if result.is_ambiguous:
        raise _ambiguous_error(result)
    if result.status is ResolutionStatus.ERROR:
        raise _resolution_error(result.query_text or "", result)
    return None
