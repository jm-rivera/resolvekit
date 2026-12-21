"""Public group lookups against the bundled catalogue."""

from collections.abc import Iterator

import pytest

from resolvekit import Resolver


@pytest.fixture(scope="module")
def group_resolver() -> Iterator[Resolver]:
    with Resolver.from_modules(
        module_ids=["geo.countries", "geo.regions", "geo.continental_unions"],
        warm=False,
    ) as resolver:
        yield resolver
