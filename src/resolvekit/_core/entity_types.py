"""The check of the entity types that a caller names."""

from collections.abc import Collection
from functools import lru_cache

from resolvekit._core.renamed import RENAMED_ENTITY_TYPES


def check_entity_types(
    value: str | Collection[str], *, argument: str
) -> frozenset[str]:
    """Return the entity types that a caller named, as a set.

    Whether loaded data has the types is a separate check, which warns.

    Args:
        value: One entity type or a collection of them.
        argument: What the caller set, for the error message.

    Raises:
        ValueError: If there is no type, a blank one, or one that has a new name.
        TypeError: If *value* is not a string or a collection of strings.
    """
    kinds = [value] if isinstance(value, str) else value
    if not isinstance(kinds, Collection) or not all(isinstance(k, str) for k in kinds):
        raise TypeError(
            f"{argument} must be an entity type or a collection of them, such as "
            f"['org.institution']; got {value!r}"
        )
    checked = frozenset(kinds)
    if not checked or not all(kind.strip() for kind in checked):
        raise ValueError(
            f"{argument} must name at least one entity type, and none blank"
        )
    if renamed := sorted(checked & RENAMED_ENTITY_TYPES.keys()):
        old, new = renamed[0], RENAMED_ENTITY_TYPES[renamed[0]]
        raise ValueError(f"{argument}: the entity type {old!r} is now {new!r}")
    return checked


# Suggestions check the few types of a pack for every candidate.
@lru_cache(maxsize=256)
def has_type(entity_type: str, prefixes: frozenset[str] | None) -> bool:
    """Whether *entity_type* is one of *prefixes* or nested below one."""
    return prefixes is None or any(
        entity_type == prefix or entity_type.startswith(f"{prefix}.")
        for prefix in prefixes
    )
