"""Bulk regressions: array-like context cells and ERROR rows in crosswalks."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from resolvekit import ResolutionStatus, Resolver
from resolvekit.core.api.bulk.rows import _typed_key
from resolvekit.core.model import CandidateSummary, ResolutionResult
from resolvekit.core.model.bulk_result import BulkResult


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


def test_crosswalk_skips_error_rows(countries: Resolver) -> None:
    pd = pytest.importorskip("pandas")
    result = countries.bulk(
        values=["France", "France", "Canada"],
        context={"country": pd.Series([None, "None", "None"], dtype=object)},
        on_error="null",
    )
    assert result.source[1].status is ResolutionStatus.ERROR
    assert result.source[2].status is ResolutionStatus.ERROR
    crosswalk = result.to_crosswalk()
    assert "France" in crosswalk
    assert "Canada" not in crosswalk


def test_a_review_choice_is_read_as_the_listed_id(tmp_path: Path) -> None:
    result = BulkResult(
        values=[None],
        kind="list",
        source=[
            ResolutionResult(
                status=ResolutionStatus.AMBIGUOUS,
                query_text="Twin",
                candidates=tuple(
                    CandidateSummary(entity_id=e) for e in ("IGNORE", " A17 ")
                ),
            )
        ],
    )
    path = tmp_path / "review.csv"
    path.write_text("value,chosen\nTwin, A17 \n", encoding="utf-8")
    assert result.to_crosswalk(path)._get("Twin") == " A17 "
    path.write_text("value,chosen\nTwin,IGNORE\n", encoding="utf-8")
    with pytest.raises(ValueError, match="IGNORE"):
        result.to_crosswalk(path)
