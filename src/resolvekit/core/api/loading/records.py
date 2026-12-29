"""Make the functions of matchers that are built from the loaded records."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from itertools import batched
from typing import TYPE_CHECKING, cast

from resolvekit.capabilities import FromRecords
from resolvekit.capabilities._compiler import check_function

if TYPE_CHECKING:
    from resolvekit.capabilities._compiler import BoundMatcher
    from resolvekit.core.model import EntityRecord
    from resolvekit.core.store import EntityStore

_BATCH = 1000


class StoredRecords:
    """The records of the domains that one matcher applies to."""

    def __init__(self, stores: Sequence[EntityStore]) -> None:
        self._stores = stores

    def names(self) -> Iterator[tuple[str, str]]:
        for store in self._stores:
            rows = cast(
                "Iterator[tuple[str, str, str, str]]",
                store.iter_names(with_name_meta=True),
            )
            for _, entity_id, _, value in rows:
                yield value, entity_id

    def entities(self) -> Iterator[EntityRecord]:
        for store in self._stores:
            for ids in batched(sorted(store.all_entity_ids()), _BATCH):
                yield from store.bulk_get_entities(list(ids)).values()


def build_matchers(
    matchers: Sequence[BoundMatcher], stores: Mapping[str, EntityStore]
) -> tuple[BoundMatcher, ...]:
    """Replace each ``FromRecords`` with the function that it makes.

    Raises:
        TypeError: If ``build`` does not return an ordinary function.
    """
    return tuple(_built(bound, stores) for bound in matchers)


def _built(bound: BoundMatcher, stores: Mapping[str, EntityStore]) -> BoundMatcher:
    matcher = bound.matcher
    if not isinstance(matcher.function, FromRecords):
        return bound
    records = StoredRecords([stores[domain] for domain in sorted(bound.domains)])
    function = matcher.function.build(records)
    if not callable(function):
        raise TypeError(
            f"FromRecords of matcher {matcher.name!r} must return a function, "
            f"got {type(function).__name__}"
        )
    check_function(function, f"Matcher {matcher.name!r}")
    return replace(bound, matcher=replace(matcher, function=function))
