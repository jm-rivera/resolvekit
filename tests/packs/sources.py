"""Look up the sources of a pack by name."""


def find_source(pack, name: str):
    """Return the source with this name, or None."""
    return next((source for source in pack.sources if source.name == name), None)
