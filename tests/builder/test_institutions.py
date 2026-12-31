"""One record for each organization."""

import re
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path

import pytest

from resolvekit._core.linking import retired
from resolvekit.builder import institutions, oecd_curation, organization_countries
from resolvekit.builder.institutions import build_institution_contributions
from resolvekit.builder.pipeline.enrich import enrich_organizations
from resolvekit.builder.source_files import SourceFileError
from scripts.build.build_organizations import DATA_ROOT, rebuild
from tests.builder.test_oecd_curation import _database

UNICEF = "org/oecd:provider:963"
OLD = "UN_Children_Fund"
BDEAC = "Dev_Bank_of_the_Central_African_States"
ESCAP = "undata-geo/G00600010"


def _pairs(rows: list[dict[str, object]], *keys: str) -> set[tuple[object, ...]]:
    return {tuple(row[key] for key in keys) for row in rows}


def test_a_replacement_takes_the_rows_of_the_retired_record(tmp_path: Path) -> None:
    org = _database(
        tmp_path / "org.sqlite",
        {
            UNICEF: ("org.institution", ["UNICEF"], {"oecd:provider": "963"}),
            OLD: (
                "org.institution",
                ["United Nations Children's Fund (UNICEF)", "UN_Children Fund"],
                {"dcid": OLD, "oecd:provider": "0"},
            ),
            "child": ("org.institution", ["Child"], {}),
            BDEAC: ("org.institution", ["Dev Bank_of the States", "BDEAC"], {}),
        },
    )
    geo = _database(
        tmp_path / "geo.sqlite", {ESCAP: ("geo.region", ["ESCAP"], {"undata": "g1"})}
    )
    with closing(sqlite3.connect(org)) as db, db:
        db.execute(
            "INSERT INTO relations VALUES('child','subsidiary_of',?,NULL,'2020-01-01')",
            (OLD,),
        )

    found = build_institution_contributions({"geo": geo, "org": org})

    rows = found["org"]
    # organization_names.yaml adds the names in other languages.
    names = [
        row
        for row in rows.names
        if row["lang"] in ("", "en") and row["entity_id"] != BDEAC
    ]
    assert _pairs(names, "entity_id", "value") == {
        (UNICEF, "United Nations Children's Fund (UNICEF)"),
        (UNICEF, "United Nations Children's Fund"),
        (ESCAP, "ESCAP"),
    }
    # The name to show replaces one that was built from an ID.
    assert _pairs(rows.canonical_names, "entity_id", "value") == {
        (BDEAC, "Development Bank of the Central African States")
    }
    assert _pairs(rows.names_to_delete, "entity_id", "value_norm") == {
        (BDEAC, "dev bank_of the states")
    }
    # The replacement keeps its own provider code.
    assert _pairs(rows.codes, "entity_id", "system", "value") == {
        (UNICEF, "dcid", OLD),
        (ESCAP, "undata", "g1"),
    }
    assert _pairs(rows.relations, "entity_id", "target_id", "valid_until") == {
        ("child", UNICEF, "2020-01-01")
    }
    # An institution that UN statistics list as a region moves to the org database.
    assert _pairs(rows.entities, "entity_id", "entity_type") == {
        (ESCAP, "org.institution")
    }


def test_bodies_and_lists_of_countries_get_their_type(tmp_path: Path) -> None:
    records = {
        "undata-geo/G00500250": ("geo.region", ["ECOWAS"], {}),
        "groups/UN.LDC": ("geo.organization", ["LDC"], {}),
        "groups/NATO": ("geo.organization", ["NATO"], {}),
    }
    geo = _database(tmp_path / "geo.sqlite", records)
    enrich_organizations({"geo": geo})
    with closing(sqlite3.connect(geo)) as db:
        kinds = dict(db.execute("SELECT entity_id, entity_type FROM entities"))
    assert {one: kinds[one] for one in records} == {
        "undata-geo/G00500250": "geo.organization",
        "groups/UN.LDC": "geo.region",
        "groups/NATO": "geo.organization",
    }


@pytest.fixture
def source_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[Path, str, str], None]]:
    """Return a function that edits a copy of a source file and uses the copy."""

    def edit(path: Path, old: str, new: str) -> None:
        text = path.read_text(encoding="utf-8")
        assert old in text
        copy = tmp_path / "data" / path.name
        copy.parent.mkdir(exist_ok=True)
        copy.write_text(text.replace(old, new, 1), encoding="utf-8")
        for module, constant in (
            (institutions, "_TRANSLATIONS_YAML"),
            (institutions, "_RETIRED_IDS_JSON"),
            (oecd_curation, "_CURATION_YAML"),
            (organization_countries, "_COMPANY_COUNTRIES_YAML"),
        ):
            if getattr(module, constant) == path:
                monkeypatch.setattr(module, constant, copy)
        if path.name == "retired_ids.json":
            monkeypatch.setattr(retired, "files", lambda _: tmp_path)
            retired.retired_ids.cache_clear()

    yield edit
    monkeypatch.undo()
    retired.retired_ids.cache_clear()


def _problems(output: Path) -> tuple[str, ...]:
    with pytest.raises(SourceFileError) as caught:
        rebuild(DATA_ROOT, output=output)
    assert not output.exists()
    return caught.value.problems


def test_files_with_a_wrong_form_are_refused_together(
    tmp_path: Path, source_files: Callable[[Path, str, str], None]
) -> None:
    source_files(
        institutions._TRANSLATIONS_YAML,
        "names:\n",
        "names:\n  org/oecd:provider:104: {french: [NDF], es: NDF, zh-Hant: [NDF]}\n",
    )
    source_files(
        institutions._RETIRED_IDS_JSON,
        "{\n",
        '{\n  "CGIAR": {"replacement": "org/oecd:provider:1055"},\n',
    )
    problems = _problems(tmp_path / "out")
    names = "organization_names.yaml: names: org/oecd:provider:104: "
    for problem, expected in zip(
        problems,
        (
            f"{names}french: .*'fr'",
            rf"{names}es: .*Write \[NDF\]",
            f"{names}zh-Hant: .*'zh'",
            "retired_ids.json: line .*'CGIAR' is given twice",
        ),
        strict=True,
    ):
        assert re.match(expected, problem), problem


def test_a_company_needs_one_country(
    tmp_path: Path, source_files: Callable[[Path, str, str], None]
) -> None:
    path = organization_countries._COMPANY_COUNTRIES_YAML
    siemens = "figi/BBG001S69GV4"
    source_files(path, f"  - {siemens}  # Siemens AG\n", "")
    (problem,) = _problems(tmp_path / "out")
    assert problem.startswith(f"company_countries.yaml: {siemens} is missing")
    source_files(path, "countries:\n", f"countries:\n  AT:\n  - {siemens}\n")
    (problem,) = _problems(tmp_path / "out")
    assert siemens in problem


def test_a_comma_too_many_in_the_retired_ids_is_refused(
    tmp_path: Path, source_files: Callable[[Path, str, str], None]
) -> None:
    source_files(
        institutions._RETIRED_IDS_JSON,
        "{\n",
        '{\n  "Nordic": {"replacement": "org/oecd:provider:104",},\n',
    )
    (problem,) = _problems(tmp_path / "out")
    assert problem.startswith("retired_ids.json: line 2: ")


def test_a_row_without_a_trace_in_the_packs_does_not_stop_the_next_build(
    tmp_path: Path, source_files: Callable[[Path, str, str], None]
) -> None:
    source_files(
        institutions._RETIRED_IDS_JSON,
        "{\n",
        '{\n  "groups/EU27_2007": {"replacement": "EuropeanUnion"},\n',
    )
    root = tmp_path / "packs"
    shutil.copytree(DATA_ROOT, root)
    assert "geo.continental_unions" in rebuild(root)
    assert rebuild(root) == []


def test_ids_and_names_are_compared_with_the_packs(
    tmp_path: Path, source_files: Callable[[Path, str, str], None]
) -> None:
    source_files(
        institutions._TRANSLATIONS_YAML,
        "names:\n",
        "names:\n  org/oecd:provider:99999: {fr: [Rien]}\n"
        "  UN_Children_Fund: {fr: [UNICEF]}\n"
        "  org/oecd:provider:104: {fr: [USAID]}\n",
    )
    source_files(
        oecd_curation._CURATION_YAML,
        "agencies:\n",
        'agencies:\n  "BEL:10": {name: Nordic Development Fund}\n',
    )
    source_files(
        institutions._RETIRED_IDS_JSON,
        "{\n",
        '{\n  "Nordic_Investment_Bank": {"replacement": "org/oecd:provider:99999"},\n'
        '  "European_Investment_Bank": {"replacement": "CGIAR"},\n'
        '  "groups/G7": {"replacement": "groups/G7"},\n'
        # The provider has the dcid code of another retired record.
        '  "West_African_Development_Bank": {"replacement": "org/oecd:provider:913"},\n',
    )
    problems = "\n".join(_problems(tmp_path / "out"))
    for expected in (
        "org/oecd:provider:99999: fr: no pack has org/oecd:provider:99999",
        f"{OLD}: fr: {OLD} is retired. Write {UNICEF}",
        "USA:1: names: 'USAID' is also a name of org/oecd:provider:104",
        "BEL:10: name: 'Nordic Development Fund' is also a name of org/oecd:provider:104",
        "Nordic_Investment_Bank: no pack has the replacement org/oecd:provider:99999",
        "European_Investment_Bank: the replacement CGIAR is itself retired",
        "groups/G7: the row leads back to itself",
        'West_African_Development_Bank: .*Add "dcid"',
    ):
        assert re.search(expected, problems), expected


def test_the_packs_match_the_curated_lists(tmp_path: Path) -> None:
    assert rebuild(DATA_ROOT, output=tmp_path) == []
