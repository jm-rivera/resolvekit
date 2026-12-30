"""Exact name lookup shared by the sources of several packs."""

from collections.abc import Sequence

from resolvekit._core.store import EntityStore
from resolvekit._core.store.name_index import WHOLE_NAME


def owners_of_names(
    store: EntityStore, names: Sequence[str]
) -> dict[str, tuple[float, str, str]]:
    """Return the raw score, matched field and stored name for each owner of *names*.

    The canonical name of an entity comes before its other names.
    """
    owners: dict[str, tuple[float, str, str]] = {}
    for name in names:
        for eid in store.lookup_name_exact(name, name_kinds={"canonical"}):
            owners.setdefault(eid, (1.0, "name.canonical", name))
    for name in names:
        for eid in store.lookup_name_exact(
            name, name_kinds={"alias", "endonym", "exonym", WHOLE_NAME}
        ):
            owners.setdefault(eid, (0.95, "name.alias", name))
    return owners
