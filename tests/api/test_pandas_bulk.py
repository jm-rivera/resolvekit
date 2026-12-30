"""Public pandas bulk handling for nullable inputs and repeated values."""

import pandas as pd
import pytest

from resolvekit import Resolver
from resolvekit._core.model import ReasonCode, ResolutionStatus


@pytest.mark.parametrize(
    ("values", "dtype", "from_system", "ids"),
    [
        ([], "object", None, []),
        ([None, pd.NA], "object", None, [None, None]),
        (
            ["France", None, "France"],
            "category",
            None,
            ["country/FRA", None, "country/FRA"],
        ),
        ([4, pd.NA, 4], "Int64", "iso_numeric", ["country/AFG", None, "country/AFG"]),
        (
            [4, 8, 4],
            "int64",
            "iso_numeric",
            ["country/AFG", "country/ALB", "country/AFG"],
        ),
    ],
)
def test_pandas_bulk_preserves_shape_and_decisions(values, dtype, from_system, ids):
    index = pd.Index(range(10, 10 + len(values)), name="row")
    series = pd.Series(values, dtype=dtype, index=index, name="places")
    with Resolver.auto(warm=False) as resolver:
        result = resolver.bulk(values=series, to=None, from_system=from_system)
        pivot = resolver.bulk(values=series, to="iso3", from_system=from_system)

    assert result.values.index.equals(index)
    assert pivot.index.equals(index)
    assert result.values.name == pivot.name == series.name
    assert [row.entity_id for row in result.source] == ids
    assert pivot.isna().tolist() == [entity_id is None for entity_id in ids]
    for row, entity_id in zip(result.source, ids, strict=True):
        if entity_id is None:
            assert row.status == ResolutionStatus.NO_MATCH
            assert row.reasons == (ReasonCode.INVALID_QUERY,)
    if len(ids) == 3:
        assert result.source[0] is result.source[2]


@pytest.mark.parametrize("library", ["pandas", "polars"])
def test_accessor_keeps_its_resolver_open_during_a_batch(library, monkeypatch):
    import importlib

    from resolvekit._core.api import bulk

    frame = pytest.importorskip(library)
    importlib.import_module(f"resolvekit._{library}_integration").register()
    active = []
    dispatch = bulk._bulk_dispatch

    def observe(**kwargs):
        active.append(kwargs["resolver"]._active_calls)
        return dispatch(**kwargs)

    monkeypatch.setattr(bulk, "_bulk_dispatch", observe)
    with Resolver.from_records(
        [{"name": "North", "sku": "N1"}],
        name="name",
        codes=["sku"],
        cache=False,
        warm=False,
    ) as resolver:
        monkeypatch.setattr("resolvekit._convenience._get_default", lambda: resolver)
        if library == "pandas":
            found = frame.Series(["North"]).resolvekit.resolve(to="sku")
        else:
            table = frame.DataFrame({"name": ["North"]})
            found = table.select(frame.col("name").resolvekit.resolve(to="sku"))["name"]
    assert list(found) == ["N1"]
    assert set(active) == {1}
