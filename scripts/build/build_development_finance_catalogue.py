"""Build the bundled development finance records from DFO and UN sources."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from urllib.request import Request, urlopen

DFO_REVISION = "9c2916be5c2242dada67dbd50baa252cbdda3475"
DFO_ENTITIES = "tests/fixtures/entity_resolution/entities.json"
DFO_ALIASES = (
    "packages/dfo-data-tools/src/dfo_data_tools/indexes/entity_resolution/data/"
    "curated_aliases.json"
)
UN_NODE_URL = "https://unsd-datacommons.gcp.un-icc.cloud/core/api/v2/node"
# The DFO list has 904 for IDA, with 905 as an alias. In the OECD's provider list
# (https://development-finance-codelists.oecd.org/CodesList.aspx) IDA is 905, and no
# provider is 904, which stays as the alias.
IDA = "InternationalDevelopmentAssociation"
UN_ORG_TYPE = "undata/INTERNATIONAL_ORGANIZATION"
OUTPUT = Path(__file__).resolve().parents[2] / "src/resolvekit/catalogues/data"


def read_dfo_file(checkout: Path, path: str) -> bytes:
    return subprocess.check_output(
        ["git", "-C", str(checkout), "show", f"{DFO_REVISION}:{path}"]
    )


def read_un_nodes(snapshot: Path | None) -> list[dict[str, str]]:
    if snapshot is not None:
        payload = json.loads(snapshot.read_bytes())
    else:
        request = Request(
            UN_NODE_URL,
            data=json.dumps({"nodes": [UN_ORG_TYPE], "property": "<-typeOf"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=30) as response:
            payload = json.load(response)
    nodes = payload["data"][UN_ORG_TYPE]["arcs"]["typeOf"]["nodes"]
    if payload.get("nextToken") or not nodes:
        raise ValueError("Incomplete UN organization list")
    ids = {node["dcid"] for node in nodes}
    if len(ids) != len(nodes) or any(
        not key.startswith(UN_ORG_TYPE + "-") for key in ids
    ):
        raise ValueError("Unexpected UN organization identifiers")
    return nodes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dfo_checkout", type=Path, help="Local DFO API git checkout")
    parser.add_argument(
        "--un-json",
        type=Path,
        help="Saved UN node response. When omitted, fetch the current UN records.",
    )
    args = parser.parse_args()

    entities = json.loads(read_dfo_file(args.dfo_checkout, DFO_ENTITIES))
    curated = json.loads(read_dfo_file(args.dfo_checkout, DFO_ALIASES))
    records = [
        {
            "id": entity["dcid"],
            "dcid": entity["dcid"],
            "dac_code": entity["dac_code"],
            "name": entity["name"],
            "aliases": list(
                dict.fromkeys([*entity["aliases"], *curated.get(entity["dcid"], [])])
            ),
            "entity_type": f"org.{entity['kind']}",
        }
        for entity in entities
    ]
    [ida] = [record for record in records if record["id"] == IDA]
    if ida["dac_code"] != "904" or "905" not in ida["aliases"]:
        raise ValueError(
            "DFO changed the codes of IDA. Remove or update the correction"
        )
    ida["dac_code"] = "905"
    ida["aliases"] = ["904" if name == "905" else name for name in ida["aliases"]]

    by_name = {}
    for record in records:
        by_name.setdefault(record["name"], []).append(record)

    for node in read_un_nodes(args.un_json):
        name = node["name"]
        matches = by_name.get(name, [])
        if len(matches) > 1:
            raise ValueError(f"Multiple DFO entities have the UN name {name!r}")
        if matches:
            record = matches[0]
            if "undata_org" in record:
                raise ValueError(f"Multiple UN organizations have the name {name!r}")
            record["undata_org"] = node["dcid"]
        else:
            records.append(
                {
                    "id": node["dcid"],
                    "name": name,
                    "aliases": [],
                    "entity_type": "org.organisation",
                    "undata_org": node["dcid"],
                }
            )

    OUTPUT.mkdir(parents=True, exist_ok=True)
    records.sort(key=lambda record: record["id"])
    (OUTPUT / "development_finance.json").write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (OUTPUT / "DFO-LICENSE").write_bytes(read_dfo_file(args.dfo_checkout, "LICENSE"))


if __name__ == "__main__":
    main()
