"""Refresh the public Data Commons benchmark cache from the committed queries."""

from __future__ import annotations

import gzip
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from benchmarks.core.engine import _ONLINE_DEFAULT_DATASETS
from benchmarks.core.loader import load_dataset
from benchmarks.tools.data_commons import (
    _DC_INSTANCE,
    _SNAPSHOT,
    DataCommonsAdapter,
    _snapshot,
)


def query_names() -> list[str]:
    """Collect just the text sent to /resolve, without evaluation labels."""
    return sorted(
        {
            q.text.strip()
            for dataset in _ONLINE_DEFAULT_DATASETS
            for q in load_dataset(dataset)
            if q.entity_type in DataCommonsAdapter.spec.entity_types and q.text.strip()
        }
    )


def extract(names: list[str], payload: dict[str, Any]) -> dict[str, list[str]]:
    """Match by returned node, never response order.

    An empty or missing candidate list is a valid negative result.
    """
    found: dict[str, list[str]] = {}
    for entity in payload["entities"]:
        name = entity["node"]
        if name in found or name not in names:
            raise ValueError(f"Unexpected or duplicate response for {name!r}")
        candidates = entity.get("candidates", [])
        if not isinstance(candidates, list):
            raise ValueError(f"Invalid candidate list for {name!r}")
        ids = [item["dcid"] for item in candidates]
        if not all(isinstance(item, str) and item for item in ids):
            raise ValueError(f"Invalid candidate for {name!r}")
        found[name] = ids
    if set(found) != set(names):
        raise ValueError(
            f"Incomplete response for {len(set(names) - set(found))} names"
        )
    return found


def refresh(destination: Path = _SNAPSHOT) -> None:
    names = query_names()
    if not names:
        raise ValueError("No benchmark names found")
    adapter = DataCommonsAdapter(refresh=True)
    adapter.warmup()
    results = {}
    for offset in range(0, len(names), 100):
        batch = names[offset : offset + 100]
        payload = adapter.fetch_names(batch)
        results.update(extract(batch, payload))
        print(f"{len(results)} of {len(names)}", flush=True)
    snapshot = {
        "instance": _DC_INSTANCE,
        "retrieved": datetime.now(UTC).date().isoformat(),
        "candidates": results,
    }
    raw = json.dumps(
        snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    temporary = destination.with_suffix(".tmp")
    with (
        temporary.open("wb") as file,
        gzip.GzipFile(filename="", mode="wb", fileobj=file, mtime=0) as compressed,
    ):
        compressed.write(raw)
    temporary.replace(destination)
    _snapshot.cache_clear()


if __name__ == "__main__":
    refresh()
