"""Build the indexes of capabilities that bring their own methods."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from functools import partial
from itertools import batched
from typing import TYPE_CHECKING, Any, cast

from resolvekit.capabilities import Capability, Match, Matcher
from resolvekit.capabilities._compiler import BoundCapability, BoundMatcher
from resolvekit.core.api.query.matchers import Check

if TYPE_CHECKING:
    from resolvekit.core.store import EntityStore


class StoredEntries:
    """The records of the stores that one capability applies to."""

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

    def attributes(self) -> Iterator[tuple[str, Mapping[str, object]]]:
        for store in self._stores:
            for ids in batched(sorted(store.all_entity_ids()), 1000):
                for entity_id, entity in store.bulk_get_entities(list(ids)).items():
                    if entity.attributes:
                        yield entity_id, entity.attributes


def build_extensions(
    extensions: Sequence[BoundCapability], stores: Mapping[str, EntityStore]
) -> tuple[list[BoundMatcher], list[Check]]:
    """Build each index once and bind it to the methods that read it."""
    matchers, checks = [], []
    for bound in extensions:
        capability = bound.capability
        index = capability.build(
            StoredEntries([stores[domain] for domain in sorted(bound.domains)])
        )
        if bound.finds:
            matcher = Matcher(
                bound.name,
                partial(_find, capability, index),
                evidence="exact" if capability.accept_from is None else "inexact",
                accept_from=capability.accept_from,
            )
            matchers.append(BoundMatcher(matcher, bound.domains))
        if bound.compares:
            checks.append(
                Check(partial(capability.compare, index=index), bound.domains)
            )
    return matchers, checks


def _find(
    capability: Capability, index: Any, texts: list[str]
) -> dict[str, Sequence[Match]]:
    return dict(zip(texts, capability.find(texts, index), strict=True))
