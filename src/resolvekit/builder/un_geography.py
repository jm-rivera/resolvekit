"""Crosswalk UN System Data Commons dimension members to existing places."""

from __future__ import annotations

import json
from pathlib import Path

from resolvekit.builder.pipeline.contribution import GraphContribution
from resolvekit.builder.sqlite.context import connect_sqlite

SEED = Path(__file__).parent / "data" / "un_geography.json"
DIMENSIONS = {"COO": "undata:coo", "GEOGRAPHY_COUNTERPART": "undata:counterpart"}
WORLD_COUNTERPART = "undata/GEOGRAPHY_COUNTERPART-G00100000"


def build_un_geography_contribution(db_path: Path) -> GraphContribution:
    """Join on UN geography codes, never on a free-text label.

    The COO aggregate for Serbia and Kosovo, stateless, Tibetan and unknown
    have no one-country interpretation. World belongs to geo.continents.
    """
    members = json.loads(SEED.read_text(encoding="utf-8"))
    with connect_sqlite(db_path) as conn:
        rows = conn.execute(
            "SELECT e.entity_id, c.value FROM entities e LEFT JOIN codes c "
            "ON e.entity_id=c.entity_id AND c.system='undata' "
            "WHERE e.entity_type='geo.country' ORDER BY e.entity_id"
        ).fetchall()

    result = GraphContribution()
    for eid, value in rows:
        # Kosovo has no unDataCode property in the base graph.
        if eid == "country/XKS":
            code = "G00001610"
        elif value and value.startswith("undata-geo:"):
            code = value.removeprefix("undata-geo:")
        else:
            continue
        for dimension, system in DIMENSIONS.items():
            if code in members[dimension]:
                dcid = f"undata/{dimension}-{code}"
                result.codes.append(
                    {
                        "entity_id": eid,
                        "system": system,
                        "value": dcid,
                        "value_norm": dcid.casefold(),
                    }
                )
    return result
