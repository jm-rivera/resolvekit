"""Throughput benchmarks for bulk resolution of pandas Series and diagnostic frames.

Each test is guarded by ``@pytest.mark.slow`` and skipped unless the
``--run-slow`` flag is passed to pytest.  Run with::

    uv run pytest tests/core/test_resolve_series_benchmark.py --run-slow --benchmark-only

These tests measure repeated bulk dispatch, including deduplication and
broadcast, with a working set that fits the query cache. The JSON report
also records the first and repeated default-cache calls and the larger
cache's first pass with normal garbage collection. Only the timed warm
rounds suspend cyclic garbage collection. The warm median budget is 1 s.
Run without parallel workers to avoid measuring contention.
"""

from pathlib import Path
from statistics import quantiles
from time import perf_counter
from typing import Any, Literal

import pandas as pd
import pytest

from resolvekit.core.api import Resolver

pytestmark = pytest.mark.benchmark(disable_gc=True)


def _measure_bulk(
    benchmark: Any, path: Path, series: pd.Series, output: Literal["series", "frame"]
) -> Any:
    kwargs = {"values": series, "to": None, "output": output}
    # The default 1,024-entry LRU cannot hold either 5k-input workload.
    # Record that behaviour separately from the warm dispatch measurement.
    with Resolver.from_datapacks(
        datapack_paths=[path], domains=["geo"], warm=False
    ) as default:
        for phase in ("first", "repeat"):
            start = perf_counter()
            baseline = default.bulk(**kwargs)
            benchmark.extra_info[f"default_{phase}_seconds"] = perf_counter() - start
        info = default.diagnostics.cache.info()
        assert info is not None
        benchmark.extra_info["default_hits"] = info.hits
        benchmark.extra_info["default_misses"] = info.misses

    # Start each case cold. Mixed input has 5,000 integers plus 160 strings.
    with Resolver.from_datapacks(
        datapack_paths=[path], domains=["geo"], cache_size=6000, warm=False
    ) as resolver:
        start = perf_counter()
        first = resolver.bulk(**kwargs)
        benchmark.extra_info["cold_seconds"] = perf_counter() - start
        cold = resolver.diagnostics.cache.info()
        assert cold is not None and cold.misses > 0
        result = benchmark.pedantic(
            resolver.bulk, kwargs=kwargs, rounds=20, iterations=1, warmup_rounds=2
        )
        warm = resolver.diagnostics.cache.info()
        assert warm is not None and warm.misses == cold.misses
        assert warm.hits > cold.hits
        benchmark.extra_info["warm_hits"] = warm.hits - cold.hits
    assert len(result.source) == len(result.values) == len(series)
    # Results from different resolvers have different private explainer
    # references. Compare every public field once per distinct result pair.
    if output == "frame":
        assert baseline.values.equals(first.values)
    else:
        assert baseline.values.index.equals(first.values.index)
        seen = set()
        for left, right in zip(baseline.values, first.values, strict=True):
            pair = (id(left), id(right))
            if pair not in seen:
                seen.add(pair)
                if left is None or right is None:
                    assert left is right
                else:
                    assert left.model_dump() == right.model_dump()
    assert first.values.equals(result.values)
    if benchmark.stats is None:
        # --benchmark-disable still exercises the functional assertions.
        return result.values
    median = benchmark.stats.stats.median
    assert median < 1.0, f"Median {median:.3f}s exceeded 1.0s budget"
    # Interpolate within the samples so p95 cannot exceed the slowest run.
    p95 = quantiles(benchmark.stats.stats.data, n=20, method="inclusive")[-1]
    assert p95 < 1.5 * median, (
        f"p95 ({p95:.3f}s) > 1.5 x median ({median:.3f}s) — unstable run"
    )
    return result.values


def _make_series(n: int, k: int) -> pd.Series:
    """Create a Series of length *n* with *k* unique string values.

    The first two values map to real entities; the rest are synthetic
    no-match tokens of the form ``"entity_NNN"``.  Values tile from a pool
    of size *k*, giving an even distribution across positions.
    """
    pool = ["United States", "United Kingdom"] + [f"entity_{i}" for i in range(k - 2)]
    values = [pool[i % k] for i in range(n)]
    return pd.Series(values)


def _make_mixed_series(n: int, k: int) -> pd.Series:
    """Include missing inputs and numeric codes in the deduplication workload."""
    values: list[Any] = _make_series(n, k).tolist()
    # ~10% NaN
    for i in range(0, n, 10):
        values[i] = float("nan")
    # 5% distinct integers and 5% NaT
    for i in range(2, n, 20):
        values[i] = i  # int
    for i in range(7, n, 20):
        values[i] = pd.NaT
    return pd.Series(values, dtype=object)


@pytest.mark.slow
def test_resolve_series_100k_rows_with_200_uniques(
    benchmark: Any, geo_test_datapack: Path
) -> None:
    """100K-row Series with 200 unique values, so dedup makes 200 resolve calls."""
    series = _make_series(n=100_000, k=200)

    result = _measure_bulk(benchmark, geo_test_datapack, series, "series")

    assert len(result) == 100_000
    assert result.iloc[1].entity_id == "country/GBR"


@pytest.mark.slow
def test_resolve_series_high_uniqueness_throughput(
    benchmark: Any, geo_test_datapack: Path
) -> None:
    """20K-row Series with 5K unique values, which stresses the O(N) broadcast loop."""
    series = _make_series(n=20_000, k=5_000)

    result = _measure_bulk(benchmark, geo_test_datapack, series, "series")

    assert len(result) == 20_000
    assert [row.entity_id for row in result.iloc[:2]] == ["country/USA", "country/GBR"]


@pytest.mark.slow
def test_resolve_series_mixed_input_throughput(
    benchmark: Any, geo_test_datapack: Path
) -> None:
    """100K-row Series with ~10% NaN and ~5% non-string values, for the coerce paths."""
    series = _make_mixed_series(n=100_000, k=200)

    result = _measure_bulk(benchmark, geo_test_datapack, series, "series")

    assert len(result) == 100_000
    assert result.iloc[1].entity_id == "country/GBR"


@pytest.mark.slow
def test_resolve_series_explained_100k_rows_with_200_uniques(
    benchmark: Any, geo_test_datapack: Path
) -> None:
    """100K-row Series with 200 unique values, in the explained DataFrame form."""
    series = _make_series(n=100_000, k=200)

    result = _measure_bulk(benchmark, geo_test_datapack, series, "frame")

    assert len(result) == 100_000
    assert list(result.columns) == [
        "value",
        "status",
        "entity_id",
        "confidence",
        "pack_id",
        "query_text",
    ]
    assert result["value"].iloc[:2].tolist() == ["country/USA", "country/GBR"]
