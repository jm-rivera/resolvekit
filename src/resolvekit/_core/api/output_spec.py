"""Compile ``to=`` outputs and read them from entities."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from resolvekit._core.api.policies import ViewOnNoValue, check_policy
from resolvekit._core.config import (
    UNSET,  # noqa: F401 - re-export; the api modules import UNSET from here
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
    KNOWN_KINDS,  # noqa: F401 - re-export; tests import KNOWN_KINDS from here
    OutputTarget,
    apply_name,
    parse_name_grammar,
)
from resolvekit._core.model.result import ResolutionStatus
from resolvekit._core.model.row_outcome import MATCH_OUTPUTS

if TYPE_CHECKING:
    from resolvekit._core.model.entity import EntityRecord
    from resolvekit._core.model.result import ResolutionResult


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


def compile_target(
    name: str,
    *,
    known_names: frozenset[str],
    known_attributes: Callable[[], frozenset[str]],
    known_languages: Callable[[], frozenset[str] | None] = lambda: None,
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
        known_languages: Returns the languages that names in the resolver scope
            have, or None if any is accepted. Called only for ``name:<language>``.

    Raises:
        UnknownOutputError: When nothing loaded has an output of this name or a name
            in this language, or a ``name:`` token is malformed.
    """
    if name == "name" or name.startswith("name:"):
        target = parse_name_grammar(name)
        if target.name_lang is not None:
            _check_language(target, known_languages())
        return target
    if name in KNOWN_PIVOTS - DERIVED_OUTPUTS:
        return OutputTarget(raw=name, kind="computed")
    if name in known_names or name in (attributes := known_attributes()):
        return OutputTarget(raw=name, kind="code")
    if name in DERIVED_OUTPUTS:
        return OutputTarget(raw=name, kind="computed")
    hint = None
    if name == "entity_id":
        hint = (
            "for the ID of one text, use resolve_id(). For a column, read entity_id "
            "from each result of bulk() without to=, or name it as one output of "
            "add_columns()"
        )
    elif name in MATCH_OUTPUTS:
        hint = (
            f"{name!r} describes the match and not the entity. Read it from the result "
            "of bulk() without to=, or name it as one output of add_columns()"
        )
    raise UnknownOutputError(
        name, sorted(known_names | attributes | KNOWN_PIVOTS), hint=hint
    )


def _check_language(target: OutputTarget, languages: frozenset[str] | None) -> None:
    """Raise if no loaded name has the language of *target*."""
    if languages is None or target.name_lang in languages:
        return
    listed = ", ".join(sorted(languages)) or "none"
    raise UnknownOutputError(
        target.raw,
        [f"name:{language}" for language in sorted(languages)],
        hint=f"no loaded name has the language {target.name_lang!r}. "
        f"Languages of the loaded names: {listed}. 'name' is the canonical name",
    )


def list_output_error(name: str) -> UnknownOutputError:
    """Build the error for an output that is a list, where one value is needed."""
    return UnknownOutputError(name, [], hint=f"{name!r} is a list, not one value")


def compile_output_spec(
    output: str | list[str],
    on_no_value: str,
    *,
    known_names: frozenset[str],
    known_attributes: Callable[[], frozenset[str]] = frozenset,
    known_languages: Callable[[], frozenset[str] | None] = lambda: None,
) -> OutputSpec:
    """Normalize, parse, classify, and validate a raw output spec.

    A single string becomes a one-element list, and
    :func:`compile_target` classifies each token. A language that no loaded name has
    counts as no value where another token of the list can give one.

    Args:
        output: One token or a list of tokens.
        on_no_value: ``"raise"``, ``"null"`` or ``"auto"``.
        known_names: See :func:`compile_target`.
        known_attributes: See :func:`compile_target`.
        known_languages: See :func:`compile_target`.

    Returns:
        A frozen ``OutputSpec``.

    Raises:
        UnknownOutputError: On bad name grammar, a name that is neither a code
            system nor an attribute, or only languages that no loaded name has.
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
                raw,
                known_names=known_names,
                known_attributes=known_attributes,
            )
        )
    if all(target.name_lang is not None for target in targets):
        languages = known_languages()
        if languages is not None and languages.isdisjoint(
            target.name_lang for target in targets
        ):
            _check_language(targets[0], languages)

    return OutputSpec(
        chain=tuple(targets), on_no_value=cast(ViewOnNoValue, on_no_value)
    )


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
