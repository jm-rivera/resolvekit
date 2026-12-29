"""Contexts that settle an ambiguous result."""

from __future__ import annotations

import math
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from resolvekit.core.engine.enrichment import derive_parent_context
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

    Each context is looked up, and kept only if it gives that candidate. A filter
    that other candidates also pass is not tried.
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
    options = {
        entity.entity_id: [
            option
            for option in _options(entity, entities, resolver)
            if option[0] in usable
            and (option[0] == "attributes" or not getattr(base, option[0]))
        ]
        for entity in entities
    }
    found = {}
    for entity_id, own in options.items():
        others = [
            option
            for other, theirs in options.items()
            if other != entity_id
            for option in theirs
        ]
        for option in own:
            if option in others:
                continue
            context = _extended(base, option)
            answer = resolver.resolve_explained(
                result.query_text,
                domain=list(domain) if domain is not None else None,
                context=context,
                timeout=math.inf,
                _matcher_answers=result._matcher_answers,
            ).result
            if answer.entity_id == entity_id:
                found[entity_id] = context
                break
    return found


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
    for name, value in entity.attributes.items():
        # An attribute that the other candidates lack says little about the choice.
        if isinstance(value, AttributeValue) and any(
            name in other.attributes for other in candidates if other is not entity
        ):
            yield "attributes", {name: value}


def _extended(base: ResolutionContext, option: _Option) -> ResolutionContext:
    """Return the public fields of *base* with one more filter."""
    name, value = option
    fields = {key: getattr(base, key) for key in ResolutionContext.model_fields}
    fields[name] = {**base.attributes, **value} if name == "attributes" else value
    return ResolutionContext(**fields)
