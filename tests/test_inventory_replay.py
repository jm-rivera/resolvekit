"""Release inventory checks independent of remote data downloads."""

import gzip
import json
from collections import Counter

import pytest

from scripts.data_maintenance.reconcile_inventory import SNAPSHOT, apply, validate_plan


def test_replay_rejects_unverified_database(tmp_path):
    snapshot = tmp_path / "test.gz"
    with gzip.open(snapshot, "wt") as handle:
        json.dump({"modules": {"geo.admin4": []}, "base": {}}, handle)
    with pytest.raises(ValueError, match="baseline"):
        apply(tmp_path, snapshot)


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "wikidataId/Q1"},
        {"id": "wikidataId/Qbad/extra"},
        {"parent": "missing"},
        {"name": "wikidataId/Q2"},
        {"lang": " "},
        {"entity_type": "org.lending_entity"},
        {"reference": ""},
    ],
)
def test_bad_admin_addition(bad):
    row = {
        "op": "add",
        "id": "wikidataId/Q2",
        "parent": "wikidataId/Q1",
        "name": "Locality",
        "lang": "en",
        "source": "register",
        "reference": "ref",
    }
    owners = {"wikidataId/Q1": "geo.admin3"}
    validate_plan({"geo.admin4": [row]}, owners)
    with pytest.raises(ValueError):
        validate_plan({"geo.admin4": [row | bad]}, owners)


def test_inventory_coverage():
    with gzip.open(SNAPSHOT, "rt", encoding="utf-8") as handle:
        plan = json.load(handle)
    assert len(plan["base"]) == 16
    assert plan["modules"].keys() <= plan["base"].keys()
    rows = [r for group in plan["modules"].values() for r in group]
    counts = Counter(r["op"] for r in rows)
    assert counts["label"] == 16957
    assert counts["add"] == 5158
    assert counts["org"] == 6
    assert counts["coordinates"] == 4431
    assert len({r["id"] for r in rows if r["op"] in {"add", "org"}}) == 5164


def test_register_parent_code_matches_planned_parent_id():
    parent = {
        "op": "add",
        "id": "wikidataId/Q2",
        "parent": "wikidataId/Q1",
        "name": "Unit",
        "lang": "en",
        "source": "elstat_2026",
        "reference": "230301",
        "codes": {"elstat": "230301"},
        "attrs": {"elstat_parent": "2303"},
    }
    child = parent | {
        "id": "wikidataId/Q3",
        "parent": parent["id"],
        "name": "Settlement",
        "reference": "24040101",
        "codes": {"elstat": "24040101"},
        "attrs": {"elstat_parent": "240401"},
    }
    with pytest.raises(ValueError, match="ELSTAT hierarchy"):
        validate_plan(
            {"geo.admin5": [child], "geo.admin4": [parent]},
            {"wikidataId/Q1": "geo.admin2"},
        )
