"""The names that ``parse()`` indexes for the entity types a caller asks for."""

from __future__ import annotations


def index_scope(
    prefixes: frozenset[str], entity_types: frozenset[str] | None
) -> frozenset[str] | None:
    """Return *prefixes* if they cover every requested type, or None for all names.

    Bind *prefixes* to get the ``index_prefixes`` of a ``ParsePolicy``.
    """
    if not entity_types:
        return None
    covered = all(
        any(kind.startswith(prefix) for prefix in prefixes) for kind in entity_types
    )
    return prefixes if covered else None
