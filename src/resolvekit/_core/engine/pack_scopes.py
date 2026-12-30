"""What a call searches in each pack, by the domains and types that it names."""

from collections.abc import Collection, Mapping

from resolvekit._core.entity_types import has_type
from resolvekit._core.model.query import PackScopes
from resolvekit._core.registry import RoutingHints


def types_from(hints: RoutingHints | None, names: Collection[str]) -> frozenset[str]:
    """Return the types of a pack that also belong to one of the domains in *names*."""
    if hints is None:
        return frozenset()
    shared = hints.types_of_other_domains
    return frozenset().union(*(shared.get(name, ()) for name in names))


def names_domain(kind: str, hints: RoutingHints | None) -> bool:
    """Whether *kind*, given as a type, stands for every type of a pack.

    In a pack that accepts any type, such as one of the user's own tables, the name of
    the domain can be the type of some of the records.
    """
    return (
        hints is not None
        and not hints.holds_other_types
        and kind in hints.type_prefixes
    )


def scope_packs(
    domains: frozenset[str] | None,
    types: Collection[str],
    packs: Mapping[str, RoutingHints | None],
) -> tuple[frozenset[str] | None, PackScopes | None]:
    """Return the packs to search for a call, and what to search in some of them.

    Args:
        domains: The domains that the call names, or None for all.
        types: The entity types that the call names.
        packs: The loaded packs and the types that they hold.

    Returns:
        The packs, or None for all of them, and the scopes of the packs whose types
        differ from those that the call names. The scopes are None if there are none.
    """
    limits: dict[str, frozenset[str] | None] = {}
    guests: set[str] = set()
    for pack_id, hints in packs.items():
        whole = any(names_domain(kind, hints) for kind in types)
        extra = types_from(hints, types)
        asked = None if whole or not types else frozenset(types) | extra
        if domains is not None and pack_id not in domains:
            found = types_from(hints, domains)
            if asked is not None:
                found = frozenset(kind for kind in found if has_type(kind, asked))
            if found:
                limits[pack_id] = found
                guests.add(pack_id)
        elif whole:
            limits[pack_id] = None
        elif extra:
            limits[pack_id] = asked
            if hints is not None and not any(
                has_type(kind, frozenset(hints.type_prefixes)) for kind in types
            ):
                guests.add(pack_id)
    if not limits:
        return domains, None
    if domains is not None:
        domains |= guests
    return domains, PackScopes(limits, frozenset(guests))
