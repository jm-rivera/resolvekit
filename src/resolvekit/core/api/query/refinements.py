"""Contexts that settle an ambiguous result."""

from __future__ import annotations

import warnings
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from resolvekit.core.engine.enrichment import derive_parent_context
from resolvekit.core.errors_base import ResolvekitWarning
from resolvekit.core.model.query import AttributeValue, ResolutionContext

if TYPE_CHECKING:
    from resolvekit.core.api.resolver import Resolver
    from resolvekit.core.model.entity import EntityRecord
    from resolvekit.core.model.result import ResolutionResult

# One field of a context, and the value to give it.
type _Option = tuple[str, Any]


def checked_refinements(
    resolver: Resolver, result: ResolutionResult
) -> dict[str, ResolutionContext]:
    """Return a context for each candidate that one more filter selects.

    Each context is passed to ``resolve()``, and kept only if it gives that
    candidate. Filters that no other candidate passes are tried first.
    """
    if (
        not result.is_ambiguous
        or not result.query_text
        or result._explanation_source is not None
    ):
        return {}
    base = result._resolve_context or ResolutionContext()
    domain = result._resolve_domain
    usable = resolver._runner.context_keys(
        frozenset(domain) if domain is not None else None
    )
    entities = [
        entity
        for candidate in result.candidates
        if (entity := resolver._read_entity(candidate.pack_id, candidate.entity_id))
    ]
    options = [
        [
            option
            for option in _options(entity, entities, resolver)
            if option[0] in usable
            and (option[0] == "attributes" or not getattr(base, option[0]))
        ]
        for entity in entities
    ]
    found = {}
    for entity, own in zip(entities, options, strict=True):
        others = [
            option for theirs in options if theirs is not own for option in theirs
        ]
        for option in sorted(own, key=others.__contains__):
            context = _extended(base, option)
            if _selected(resolver, result, context) == entity.entity_id:
                found[entity.entity_id] = context
                break
    return found


def _selected(
    resolver: Resolver, result: ResolutionResult, context: ResolutionContext
) -> str | None:
    """Return the entity that the text of *result* gives with *context*."""
    domain = result._resolve_domain
    with warnings.catch_warnings():
        # The caller did not choose this context. resolve() warns if they use it.
        warnings.simplefilter("ignore", ResolvekitWarning)
        try:
            answer = resolver.resolve(
                result.query_text,
                domain=list(domain) if domain is not None else None,
                context=context,
            )
        except ValueError:  # Such as a parent whose members on as_of are unknown.
            return None
    return answer.entity_id


def _options(
    entity: EntityRecord, candidates: list[EntityRecord], resolver: Resolver
) -> Iterator[_Option]:
    """Yield the filters that *entity* passes, the plainest first."""
    _, country = derive_parent_context(entity, resolver._runner.get_entity)
    if country is not None:
        yield "country", country
    yield "entity_types", frozenset({entity.entity_type})
    for relation in entity.relations:
        yield "parent_ids", [relation.target_id]
    # An attribute that other candidates have too says more about the choice.
    compared = {
        name for other in candidates if other is not entity for name in other.attributes
    }
    for name in sorted(entity.attributes, key=lambda name: name not in compared):
        value = entity.attributes[name]
        if isinstance(value, AttributeValue):
            yield "attributes", {name: value}


def _extended(base: ResolutionContext, option: _Option) -> ResolutionContext:
    """Return the public fields of *base* with one more filter."""
    name, value = option
    fields = {key: getattr(base, key) for key in ResolutionContext.model_fields}
    fields[name] = {**base.attributes, **value} if name == "attributes" else value
    return ResolutionContext(**fields)
