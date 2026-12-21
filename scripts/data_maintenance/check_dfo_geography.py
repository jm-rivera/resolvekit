"""Check the DFO repository's geographic vocabulary against the bundled packs."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from resolvekit import Resolver
from scripts.build.build_development_finance_catalogue import DFO_ALIASES, read_dfo_file


def check_geography(checkout: Path) -> None:
    data_dir = Path(DFO_ALIASES).parent
    modules = [
        "geo.countries",
        "geo.continents",
        "geo.continental_unions",
        "geo.regions",
    ]
    with Resolver.from_modules(module_ids=modules) as geo:
        # Several DCIDs identify both a geographic region and a DAC statistical
        # grouping. Keep both mappings instead of letting the last one win.
        crosswalk: dict[str, set[str]] = defaultdict(set)
        for file in ("region_ids.json", "group_ids.json"):
            rows = json.loads(read_dfo_file(checkout, (data_dir / file).as_posix()))
            for row in rows:
                key = row["resolvekit_id"]
                entity = geo.entity(key)
                if entity is None or entity.entity_id != key:
                    raise ValueError(f"Missing DFO geography target {key}")
                crosswalk[row["dcid"]].add(key)

        names = json.loads(
            read_dfo_file(checkout, (data_dir / "geo_names.json").as_posix())
        )
        missing = []
        for dcid, labels in names.items():
            stored = {
                name.value.casefold()
                for key in crosswalk.get(dcid, {dcid})
                if (entity := geo.entity(key)) is not None
                for name in entity.names
            }
            missing.extend(
                (dcid, label) for label in labels if label.casefold() not in stored
            )
        if missing:
            raise ValueError(f"Missing DFO place names {missing}")
        print(
            f"Verified {sum(map(len, names.values()))} names across {len(names)} DFO IDs"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path, help="Local DFO APIs checkout")
    check_geography(parser.parse_args().checkout)
