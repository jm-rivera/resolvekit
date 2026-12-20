"""Throughput benchmarks for bulk resolution of pandas Series and diagnostic frames.

Each test is guarded by ``@pytest.mark.slow`` and skipped unless the
``--run-slow`` flag is passed to pytest.  Run with::

    uv run pytest tests/core/test_resolve_series_benchmark.py --run-slow --benchmark-only

Median budget: < 1.0 s per test on a laptop.
"""

from collections.abc import Iterator
from pathlib import Path
from statistics import quantiles
from typing import Any

import pandas as pd
import pytest

from resolvekit.core.api import Resolver


@pytest.fixture(scope="module")
def benchmark_resolver(geo_test_datapack: Path) -> Iterator[Resolver]:
    with Resolver.from_datapacks(
        datapack_paths=[geo_test_datapack], domains=["geo"], warm=False
    ) as resolver:
        yield resolver


def _p95(benchmark: Any) -> float:
    """Return the p95 from raw benchmark timing data."""
    # benchmark.stats is Metadata; Metadata.stats is Stats; Stats.data is the raw list.
    data = sorted(benchmark.stats.stats.data)
    if len(data) < 2:
        return benchmark.stats.stats.median  # type: ignore[no-any-return]
    # Interpolate within the samples so p95 cannot exceed the slowest run.
    return quantiles(data, n=20, method="inclusive")[-1]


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
@pytest.mark.parametrize(
    ("n", "k", "mixed", "output"),
    [
        pytest.param(100_000, 200, False, "series", id="repeated"),
        pytest.param(20_000, 5_000, False, "series", id="high-cardinality"),
        pytest.param(100_000, 200, True, "series", id="mixed"),
        pytest.param(100_000, 200, False, "frame", id="diagnostics"),
    ],
)
def test_bulk_series_throughput(
    benchmark: Any,
    benchmark_resolver: Resolver,
    n: int,
    k: int,
    mixed: bool,
    output: str,
) -> None:
    series = (_make_mixed_series if mixed else _make_series)(n, k)
    result = benchmark(benchmark_resolver.bulk, values=series, to=None, output=output)

    assert len(result.source) == len(result.values) == n
    assert result.source[1].entity_id == "country/GBR"
    if output == "frame":
        assert list(result.values.columns) == [
            "value",
            "status",
            "entity_id",
            "confidence",
            "pack_id",
            "query_text",
        ]
        assert result.values.iloc[1]["entity_id"] == "country/GBR"
    if benchmark.stats is None:
        return  # --benchmark-disable still exercises the functional assertions.
    median = benchmark.stats.stats.median
    assert median < 1.0, f"Median {median:.3f}s exceeded 1.0s budget"
    p95 = _p95(benchmark)
    assert p95 < 1.5 * median, (
        f"p95 ({p95:.3f}s) > 1.5 x median ({median:.3f}s) — unstable run"
    )
