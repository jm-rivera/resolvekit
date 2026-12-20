"""Normalize domain scopes for query entry points."""


def _normalize_domain(domain: str | list[str] | None) -> frozenset[str] | None:
    """Convert the public ``domain`` parameter to an internal ``frozenset[str] | None``.

    Returns a frozenset (immutable + hashable) so callers can use it as a
    pack_filter without defensive copying.
    """
    if domain is None:
        return None
    domains = {domain} if isinstance(domain, str) else set(domain)
    dotted = sorted(d for d in domains if "." in d)
    if dotted:
        raise ValueError(
            f"Domain names must be simple strings (e.g., 'geo'), not dotted. "
            f"Got: {dotted}. Did you mean entity_types={set(dotted)!r} "
            f"in ResolutionContext?"
        )
    return frozenset(domains)
