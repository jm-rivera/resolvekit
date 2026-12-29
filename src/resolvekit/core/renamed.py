"""Names of modules and entity types that resolvekit no longer has."""

from collections.abc import Collection, Mapping
from types import MappingProxyType

RENAMED_MODULES: Mapping[str, str] = MappingProxyType(
    {"org.lenders": "org.institutions", "org.providers": "org.institutions"}
)
RENAMED_ENTITY_TYPES: Mapping[str, str] = MappingProxyType(
    {
        "org.development_finance_provider": "org.institution",
        "org.lending_entity": "org.institution",
    }
)


def reject_renamed_types(kinds: Collection[str], *, argument: str) -> None:
    """Raise when a caller names an entity type that has a new name.

    Args:
        kinds: The entity types the caller passed.
        argument: The argument to name in the message.

    Raises:
        ValueError: If a type has a new name.
    """
    for kind in kinds:
        if (new := RENAMED_ENTITY_TYPES.get(kind)) is not None:
            raise ValueError(f"{argument}: the entity type {kind!r} is now {new!r}")
