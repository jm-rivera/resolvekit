"""Curated OECD facts and the merging of duplicate organization records."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
import yaml

import resolvekit
from resolvekit.builder import oecd_curation
from resolvekit.builder.oecd_curation import (
    _CURATION_YAML,
    build_oecd_curation_contribution,
    rows_for,
)
from resolvekit.builder.oecd_dac import _OECD_DAC_YAML
from resolvekit.builder.pipeline.contribution import apply_contribution
from scripts.data_maintenance.refresh_org_codes import changes, contributions
from tests.builder.test_oecd_dac import _SCHEMA

DATA = Path(resolvekit.__file__).parent / "_data"
PROVIDER = "org.development_finance_provider"


def _database(path: Path, records: dict[str, tuple[str, list[str], dict[str, str]]]):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(_SCHEMA)
        for entity_id, (entity_type, names, codes) in records.items():
            db.execute(
                "INSERT INTO entities VALUES(?,?,?,?,NULL,NULL,'{}')",
                (entity_id, entity_type, names[0], names[0].casefold()),
            )
            db.executemany(
                "INSERT INTO names VALUES(?,'alias',?,?,'en','',0)",
                [(entity_id, name, name.casefold()) for name in names],
            )
            db.executemany(
                "INSERT INTO codes VALUES(?,?,?,?)",
                [(entity_id, s, v, v.lower()) for s, v in codes.items()],
            )
    return path


@pytest.fixture
def org_db(tmp_path: Path) -> Path:
    fund = "Climate Investment Funds"
    return _database(
        tmp_path / "org.sqlite",
        {
            "ClimateInvestmentFunds": (
                PROVIDER,
                [fund, "CIF"],
                {"dcid": "ClimateInvestmentFunds"},
            ),
            "org/oecd:provider:1011": (PROVIDER, [fund], {"oecd:provider": "1011"}),
            "UNDP": (PROVIDER, ["UNDP"], {"dcid": "UNDP"}),
            "org/oecd:agency:USA:22": ("org.government_organization", ["OPIC"], {}),
        },
    )


def test_rows_for_an_org_build(org_db: Path) -> None:
    contribution = build_oecd_curation_contribution([org_db])

    assert [(n["entity_id"], n["value"]) for n in contribution.names] == [
        ("org/oecd:provider:1011", "CIF")
    ]
    assert {(c["entity_id"], c["system"], c["value"]) for c in contribution.codes} == {
        ("UNDP", "oecd:provider", "959"),
        ("org/oecd:provider:1011", "dcid", "ClimateInvestmentFunds"),
    }
    edges = {
        (r["entity_id"], r["relation_type"], r["target_id"])
        for r in contribution.relations
    }
    assert edges == {
        ("UNDP", "shares_code:oecd:provider", "undata-geo/G00601500"),
        ("org/oecd:provider:1011", "shares_code:dcid", "ClimateInvestmentFunds"),
        ("org/oecd:agency:USA:22", "succeeded_by", "org/oecd:agency:USA:34"),
    }
    assert contribution.entity_validity_updates == [
        {"entity_id": "org/oecd:agency:USA:22", "valid_until": "2019-12-20"}
    ]


def test_second_run_adds_nothing(org_db: Path) -> None:
    def content() -> list[list[tuple[object, ...]]]:
        with closing(sqlite3.connect(org_db)) as db:
            return [
                sorted(db.execute(f"SELECT * FROM {table}"), key=repr)
                for table in ("entities", "names", "codes", "relations")
            ]

    runs = []
    for _ in range(2):
        rows = rows_for(build_oecd_curation_contribution([org_db]), org_db)
        with closing(sqlite3.connect(org_db)) as db, db:
            apply_contribution(conn=db, contribution=rows)
        runs.append(content())
    assert runs[0] == runs[1]


def test_rows_for_keeps_each_database_to_its_own_entities(
    org_db: Path, tmp_path: Path
) -> None:
    geo_db = _database(
        tmp_path / "geo.sqlite",
        {"geo.region/oecd:498": ("geo.region", ["America, regional"], {})},
    )
    contribution = build_oecd_curation_contribution([geo_db, org_db])
    geo_rows = rows_for(contribution, geo_db)
    assert [n["value"] for n in geo_rows.names] == [
        "Latin America & Caribbean Regional"
    ]
    assert geo_rows.codes == []
    org_rows = rows_for(contribution, org_db)
    assert {n["entity_id"] for n in org_rows.names} == {"org/oecd:provider:1011"}


def test_bundled_packs_match_the_builder() -> None:
    for module, contribution in contributions(DATA).items():
        database = DATA.joinpath(*module.split("."), "entities.sqlite")
        assert not changes(database, contribution), module


def _bundled_names(entity_id: str) -> set[str]:
    module = "geo/regions" if entity_id.startswith("DAC/") else "org/providers"
    uri = f"{(DATA / module / 'entities.sqlite').as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return {
            row[0].casefold()
            for row in db.execute(
                "SELECT value FROM names WHERE entity_id = ?", (entity_id,)
            )
        }


def test_curated_provider_codes_match_the_oecd_list_by_name() -> None:
    codes = yaml.safe_load(_CURATION_YAML.read_text(encoding="utf-8"))["provider_codes"]
    oecd = {
        str(p["code"]): p["name_en"].casefold()
        for p in yaml.safe_load(_OECD_DAC_YAML.read_text(encoding="utf-8"))["providers"]
    }
    renamed = {"1601", "1609", "1637"}
    for code, entity_id in codes.items():
        if code not in renamed:
            assert oecd[code] in _bundled_names(entity_id), code

    catalogue = json.loads(
        (DATA.parent / "catalogues/data/development_finance.json").read_bytes()
    )
    by_code = {record.get("dac_code"): record for record in catalogue}
    for code in renamed:
        record = by_code[code]
        names = {n.casefold() for n in (record["name"], *record["aliases"])}
        assert names & _bundled_names(codes[code]), code
        assert oecd[code] == record["name"].casefold()


def test_curation_file_names_every_known_section() -> None:
    curation = yaml.safe_load(oecd_curation._CURATION_YAML.read_text(encoding="utf-8"))
    assert set(curation) == {
        "version",
        "provider_codes",
        "agencies",
        "recipients",
        "recipient_continents",
        "channels",
    }
