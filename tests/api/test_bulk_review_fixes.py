"""Bulk tests for array-like context cells."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from resolvekit import Resolver
from resolvekit._core.api.bulk.rows import _typed_key


@pytest.fixture(scope="module")
def countries() -> Iterator[Resolver]:
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        yield resolver


def test_numpy_array_context_cell_does_not_crash(countries: Resolver) -> None:
    np = pytest.importorskip("numpy")
    pd = pytest.importorskip("pandas")
    cells = pd.Series(
        [np.array(["geo.country"]), np.array(["geo.country"]), None], dtype=object
    )
    result = countries.bulk(
        values=["France", "Canada", "Germany"],
        context={"entity_types": cells},
        on_error="raise",
    )
    assert len(result.source) == 3
    assert result.source[0].entity_id == "country/FRA"


class _SameRepr:
    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        return "<cell>"


def test_unhashable_context_cells_with_equal_repr_keep_distinct_keys() -> None:
    first, second = _SameRepr(), _SameRepr()
    assert _typed_key(first) == _typed_key(first)
    assert _typed_key(first) != _typed_key(second)
