"""Measure warm projection calls with the bundled geo.countries pack.

Run from the checkout root with PYTHONPATH=src. To compare revisions, run
this same file against each checkout in alternating order. Each JSON array
contains median and p95 microseconds, then retained and peak Python bytes
for one separately traced warm invocation. These are descriptive figures.
"""

import gc
import json
import sqlite3
import statistics
import time
import tracemalloc
from collections.abc import Callable
from pathlib import Path

import resolvekit
from resolvekit import Resolver


def measure(fn: Callable[[], object], n: int) -> list[float]:
    fn()
    samples = []
    for _ in range(n):
        start = time.perf_counter_ns()
        fn()
        samples.append((time.perf_counter_ns() - start) / 1000)
    return [
        round(statistics.median(samples), 2),
        round(sorted(samples)[(95 * n - 1) // 100], 2),
    ]


def main() -> None:
    if not Path(resolvekit.__file__).resolve().is_relative_to(Path.cwd()):
        raise RuntimeError("Run from the target checkout with PYTHONPATH=src")
    names = [
        "France",
        "Canada",
        "Italy",
        "Belgium",
        "Sweden",
        "Iceland",
        "Australia",
        "Japan",
    ]
    bulk = names * 128
    codes = ["FR", "CA", "IT", "BE", "SE", "IS", "AU", "JP"] * 128
    db = sqlite3.connect(
        "file:src/resolvekit/_data/geo/countries/entities.sqlite?mode=ro", uri=True
    )
    distinct = [
        x[0]
        for x in db.execute(
            "SELECT canonical_name FROM entities ORDER BY entity_id LIMIT 128"
        )
    ]
    db.close()

    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as r:
        r.warm()
        view = r.to("iso3")
        expected = ["FRA", "CAN", "ITA", "BEL", "SWE", "ISL", "AUS", "JPN"]
        assert [r.resolve(n, to="iso3") for n in names] == expected
        assert list(r.bulk(values=bulk, to="iso3")) == expected * 128
        assert (
            list(r.bulk(values=codes, from_system="iso2", to="iso3")) == expected * 128
        )
        tests: dict[str, Callable[[], object]] = {
            "raw8": lambda: [r.resolve(n) for n in names],
            "view8": lambda: [view.resolve(n) for n in names],
            "explicit8": lambda: [r.resolve(n, to="iso3") for n in names],
            "raw1024": lambda: r.bulk(values=bulk),
            "view1024": lambda: view.bulk(values=bulk),
            "explicit1024": lambda: r.bulk(values=bulk, to="iso3"),
            "code1024": lambda: r.bulk(values=codes, from_system="iso2", to="iso3"),
            "distinct128": lambda: r.bulk(values=distinct, to=None),
            "distinct_iso128": lambda: r.bulk(values=distinct, to="iso3"),
        }
        times = {
            key: measure(fn, 50 if "distinct" in key else 150)
            for key, fn in tests.items()
        }
        for key, fn in tests.items():
            gc.collect()
            tracemalloc.start()
            fn()
            retained, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            times[key].extend((retained, peak))
        print(json.dumps(times))


if __name__ == "__main__":
    main()
