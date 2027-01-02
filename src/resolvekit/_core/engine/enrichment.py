"""What tells the candidates of a result apart, and names found for a text."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable

from resolvekit._core.model import EntityRecord
from resolvekit._core.util.normalization import (
    NormalizationError,
    NormalizationProfile,
    TextNormalizer,
)

logger = logging.getLogger(__name__)

_NAMES = TextNormalizer(
    NormalizationProfile(strip_punctuation=True, strip_diacritics=True)
)

PARENT_RELATION_TYPES = frozenset(
    {"contained_in", "part_of", "member_of", "subsidiary_of"}
)


def first_found(
    *lookups: Callable[[str], EntityRecord | None] | None,
) -> Callable[[str], EntityRecord | None]:
    """Return a lookup that asks each of *lookups* in order, until one has the ID."""
    asked = [lookup for lookup in lookups if lookup is not None]

    def find(entity_id: str) -> EntityRecord | None:
        found = (lookup(entity_id) for lookup in asked)
        return next((entity for entity in found if entity is not None), None)

    return find


def _country_code(code: str) -> str:
    """Return the country of a code. A subdivision code such as "US-VT" gives "US"."""
    return code.split("-", 1)[0]


def derive_parent_context(
    entity: EntityRecord,
    get_entity: Callable[[str], EntityRecord | None] | None,
) -> tuple[str | None, str | None]:
    """Derive the ``(parent_name, parent_country)`` that tells namesakes apart.

    Takes the country from the relations, through *get_entity*, only when the entity
    carries none of its own.
    """
    # Country records carry iso2. Cities and regions hold their country in the
    # country_code field.
    if entity.iso2 is not None:
        parent_country: str | None = _country_code(entity.iso2)
    elif entity.country_code is not None:
        parent_country = _country_code(entity.country_code)
    else:
        parent_country = None
    parent_name: str | None = None

    if entity.country_code is not None and get_entity is not None:
        # The government of an agency says more than the place that it is in.
        above = [
            parent
            for kind in ("subsidiary_of", "contained_in")
            for relation in entity.relations
            if relation.relation_type == kind
            and (parent := get_entity(relation.target_id)) is not None
        ]
        # A parent in the same country says more than one in a country of the past.
        above.sort(key=lambda one: parent_country not in (one.iso2, one.country_code))
        parent_name = above[0].canonical_name if above else None

    if parent_country is None and get_entity is not None:
        # Follow the first contained_in / part_of relation to a country parent.
        for relation in entity.relations:
            if relation.relation_type not in PARENT_RELATION_TYPES:
                continue
            parent_entity = get_entity(relation.target_id)
            if parent_entity is None:
                continue
            if parent_entity.iso2 is not None:
                parent_country = _country_code(parent_entity.iso2)
                parent_name = parent_entity.canonical_name
                break
            # Not a country, so look one level further, as from city to region to country.
            for rel2 in parent_entity.relations:
                if rel2.relation_type not in PARENT_RELATION_TYPES:
                    continue
                grandparent = get_entity(rel2.target_id)
                if grandparent is not None and grandparent.iso2 is not None:
                    parent_country = _country_code(grandparent.iso2)
                    parent_name = parent_entity.canonical_name
                    break
            if parent_country is not None:
                break
    return parent_name, parent_country


def namesake_labels(
    entity: EntityRecord, get_entity: Callable[[str], EntityRecord | None]
) -> tuple[str, ...]:
    """Return what can tell *entity* from another one of its name, best first.

    These are its country, its parent and its type. A label that is not known is empty.
    """
    name, country = derive_parent_context(entity, get_entity)
    above = next(
        (
            relation.target_id
            for relation in entity.relations
            if relation.relation_type in PARENT_RELATION_TYPES
        ),
        "",
    )
    # The country of an organization may not be loaded. Its ID still tells it apart.
    parent = get_entity(above) if above else None
    return (
        name or country or "",
        above if parent is None else parent.canonical_name,
        entity.entity_type,
    )


def new_name(
    entity: EntityRecord,
    name: str,
    get_entity: Callable[[str], EntityRecord | None],
) -> str | None:
    """Return the name of *entity* now, or None if *name* is still one of its names.

    *name* comes from a review file and can have one of the labels of
    :func:`namesake_labels` in brackets after it. Accents, punctuation and capitals do
    not count. If only the label is wrong, the new name has the country or parent too.
    """
    held = set(map(_compared, _all_names(entity)))
    if _compared(name) in held:
        return None
    labels = [
        name[bracket.end() : -1]
        for bracket in re.finditer(r" \(", name)
        if name.endswith(")") and _compared(name[: bracket.start()]) in held
    ]
    if not labels:
        return entity.canonical_name
    if any(_is_label(label, entity, get_entity) for label in labels):
        return None
    country, parent, _ = namesake_labels(entity, get_entity)
    label = country or parent
    return f"{entity.canonical_name} ({label})" if label else entity.canonical_name


def _is_label(
    text: str,
    entity: EntityRecord,
    get_entity: Callable[[str], EntityRecord | None],
) -> bool:
    """Whether *text* tells the entity apart, under any name of what is above it."""
    codes = filter(None, (entity.iso2, entity.country_code))
    above = [
        relation.target_id
        for relation in entity.relations
        if relation.relation_type in PARENT_RELATION_TYPES
    ]
    parents = [parent for one in above if (parent := get_entity(one)) is not None]
    labels = {entity.entity_type, *map(_country_code, codes), *above}
    labels.update(name for parent in parents for name in _all_names(parent))
    if _compared(text) in map(_compared, labels):
        return True
    # Without the names of any parent, nothing shows that the label is wrong.
    return bool(above) and not parents


def _all_names(entity: EntityRecord) -> list[str]:
    return [entity.canonical_name, *(name.value for name in entity.names)]


def _compared(name: str) -> str:
    try:
        return _NAMES.normalize(name)
    except NormalizationError:  # Nothing but punctuation.
        return name
