"""Perf test: result.explain() re-execution overhead.

Resolves a set of country names without a query cache, caches the
ResolutionResult objects, then measures per-call cost of result.explain()
vs a fresh resolver.resolve() (also cache-free).

The query cache is disabled so that resolve() times reflect actual pipeline
cost. With the cache enabled, resolve() would return near-zero cache hits,
inflating the overhead ratio and producing a misleading failure.

Assertion: result.explain() per-call cost <= 1.5x that of a fresh resolve().
"""

from __future__ import annotations

import statistics
import time

import pytest

SAMPLE_TEXTS = [
    "United States",
    "Germany",
    "France",
    "Japan",
    "South Africa",
    "United Kingdom",
    "Brazil",
    "India",
    "China",
    "Australia",
]
MAX_OVERHEAD_RATIO = 1.5
WARMUP_RUNS = 5
MEASURED_RUNS = 50


@pytest.mark.slow
def test_result_explain_overhead() -> None:
    """result.explain() per-call overhead is <= MAX_OVERHEAD_RATIO vs fresh resolve()."""
    from resolvekit.core.api.resolver import Resolver

    # Disable query cache so resolve() times reflect pipeline cost.
    with Resolver.from_modules(
        module_ids=["geo.countries"], cache_size=0, warm=False
    ) as resolver:
        texts = [
            SAMPLE_TEXTS[i % len(SAMPLE_TEXTS)]
            for i in range(WARMUP_RUNS + MEASURED_RUNS)
        ]
        results = [
            resolver.resolve(text, as_result=True, include_entity=False)
            for text in texts
        ]
        explain_times: list[float] = []
        fresh_times: list[float] = []
        for i, (text, result) in enumerate(zip(texts, results, strict=True)):
            assert result.entity_id is not None
            # Alternate the order to share any benefit from warmed store reads.
            start = time.perf_counter()
            if i % 2:
                scorecard = result.explain()
                middle = time.perf_counter()
                fresh = resolver.resolve(text, as_result=True, include_entity=False)
                explain, resolve = middle - start, time.perf_counter() - middle
            else:
                fresh = resolver.resolve(text, as_result=True, include_entity=False)
                middle = time.perf_counter()
                scorecard = result.explain()
                resolve, explain = middle - start, time.perf_counter() - middle
            assert scorecard.entity_id == fresh.entity_id == result.entity_id
            if i >= WARMUP_RUNS:
                explain_times.append(explain)
                fresh_times.append(resolve)

    explain_mean_ms = statistics.mean(explain_times) * 1000
    fresh_mean_ms = statistics.mean(fresh_times) * 1000
    overhead_ratio = (
        explain_mean_ms / fresh_mean_ms if fresh_mean_ms > 0 else float("inf")
    )

    assert overhead_ratio <= MAX_OVERHEAD_RATIO, (
        f"explain() overhead ratio {overhead_ratio:.2f}x > {MAX_OVERHEAD_RATIO:.1f}x limit "
        f"(explain mean={explain_mean_ms:.3f} ms, resolve mean={fresh_mean_ms:.3f} ms)"
    )
