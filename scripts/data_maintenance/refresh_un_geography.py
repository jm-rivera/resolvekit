"""Fetch the two UN System Data Commons geography dimensions for review."""

from __future__ import annotations

import json
from urllib.request import Request, urlopen

from resolvekit.builder.un_geography import DIMENSIONS, SEED

# This is the Data Commons deployment used by data.un.org.
_ENDPOINT = "https://unsd-datacommons.gcp.un-icc.cloud/core/api/v2/node"


def fetch_members(dimension: str) -> list[str]:
    node = f"undata/{dimension}"
    request = Request(
        _ENDPOINT,
        data=json.dumps({"nodes": [node], "property": "<-typeOf"}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=60) as response:
        payload = json.load(response)
    if payload.get("nextToken"):
        raise ValueError(f"Incomplete listing for {node}")
    rows = payload["data"][node]["arcs"]["typeOf"]["nodes"]
    if not rows or any(not r["dcid"].startswith(node + "-") for r in rows):
        raise ValueError(f"Unexpected member list for {node}")
    return sorted({row["dcid"].removeprefix(node + "-") for row in rows})


if __name__ == "__main__":
    snapshot = {key: fetch_members(key) for key in DIMENSIONS}
    SEED.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")
