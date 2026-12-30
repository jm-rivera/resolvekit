"""Compiled OutputSpec value object and apply-time runtime.

``OutputSpec`` is the frozen, validated representation of an output chain plus
its miss policy.

Public symbols
--------------
UNSET               — sentinel distinguishing "omitted" from explicit None
OutputTarget        — one link in an output chain (re-exported from name_grammar)
OutputSpec          — compiled chain + on_no_value policy
parse_name_grammar  — parse a ``name[:<lang|kind>][:<script>]`` token (re-exported)
compile_target      — decide what one output name reads, or reject it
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

from resolvekit._core.api.policies import ViewOnNoValue, check_policy
from resolvekit._core.config import (
    UNSET,  # noqa: F401 — re-export; the api modules import UNSET from here
)
from resolvekit._core.errors import (
    OutputMissingError,
    UnknownOutputError,
    _ambiguous_error,
    _resolution_error,
)
from resolvekit._core.model.entity_attributes import (
    DERIVED_OUTPUTS,
    KNOWN_PIVOTS,
    read_stored,
)
from resolvekit._core.model.name_grammar import (
    KNOWN_KINDS,  # noqa: F401 — re-export; tests import KNOWN_KINDS from here
    OutputTarget,
    apply_name,
    parse_name_grammar,
)
from resolvekit._core.model.result import ResolutionStatus

if TYPE_CHECKING:
    from resolvekit._core.model.entity import EntityRecord
    from resolvekit._core.model.result import ResolutionResult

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


def compile_target(
    name: str,
    *,
    known_names: frozenset[str],
    known_attributes: Callable[[], frozenset[str]],
) -> OutputTarget:
    """Decide what one output name reads, from the names in the loaded data.

    A derived output, such as ``flag``, applies only where nothing loaded has a code
    or attribute of that name. An entity without the user's value then gives nothing,
    so one column never holds both.

    Args:
        name: One output name.
        known_names: Code systems and declared columns in the resolver scope.
        known_attributes: Returns the attribute names in the resolver scope.
            Called only for a name that is not in *known_names*.

    Raises:
        UnknownOutputError: When nothing loaded has an output of this name, or a
            ``name:`` token is malformed.
    """
    if name == "name" or name.startswith("name:"):
        return parse_name_grammar(name)
    if name in KNOWN_PIVOTS - DERIVED_OUTPUTS:
        return OutputTarget(raw=name, kind="computed")
    if name in known_names or name in (attributes := known_attributes()):
        return OutputTarget(raw=name, kind="code")
    if name in DERIVED_OUTPUTS:
        return OutputTarget(raw=name, kind="computed")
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

    ``output`` is normalised to a list (single string → one-element list), and
    :func:`compile_target` classifies each token.

    Args:
        output: One token or a list of tokens.
        on_no_value: ``"raise"``, ``"null"`` or ``"auto"``.
        known_names: See :func:`compile_target`.
        known_attributes: See :func:`compile_target`.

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
        targets.append(
            compile_target(
                raw, known_names=known_names, known_attributes=known_attributes
            )
        )

    return OutputSpec(
        chain=tuple(targets), on_no_value=cast(ViewOnNoValue, on_no_value)
    )


# ---------------------------------------------------------------------------
# Applying an output to an entity
# ---------------------------------------------------------------------------


def missing_output(
    entity: EntityRecord, target: OutputSpec | OutputTarget
) -> OutputMissingError:
    """Build the error for an entity that lacks an output."""
    return OutputMissingError(
        entity_id=entity.entity_id,
        requested=(target.chain[-1] if isinstance(target, OutputSpec) else target).raw,
        available_codes=sorted(entity.codes_dict),
    )


def read_chain(entity: EntityRecord, spec: OutputSpec) -> str | None:
    """Return the first value in the chain that *entity* has, as text.

    An empty string counts as no value.
    """
    for target in spec.chain:
        value = read_target(entity, target)
        if value is not None:
            return str(value)
    return None


def read_target(
    entity: EntityRecord, target: OutputTarget | type[EntityRecord]
) -> object:
    """Return the value of a single ``to=`` output, in its stored type, or ``None``.

    An empty string counts as no value.

    Args:
        entity: The entity to read.
        target: A compiled output, or ``EntityRecord`` for the entity itself.
    """
    if isinstance(target, type):
        return entity
    if target.kind == "name":
        value = apply_name(entity, target)
    elif target.kind == "code":
        value = read_stored(entity, target.raw)
    else:
        value = getattr(entity, target.raw)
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


def apply_target(
    entity: EntityRecord, target: OutputTarget | type[EntityRecord]
) -> object:
    """Return a single ``to=`` output of one entity. See :func:`read_target`.

    Raises:
        OutputMissingError: When the entity lacks the output.
    """
    value = read_target(entity, target)
    if value is None and isinstance(target, OutputTarget):
        raise missing_output(entity, target)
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
