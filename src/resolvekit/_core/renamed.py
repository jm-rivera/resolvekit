"""Names of modules and entity types that resolvekit no longer has."""

from collections.abc import Mapping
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
