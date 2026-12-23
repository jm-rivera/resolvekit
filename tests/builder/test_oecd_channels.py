"""Merging the two OECD channel lists, and reading the code workbook."""

from pathlib import Path

import pytest

from resolvekit.builder.oecd_dac import _merge_channels


def _row(code: str, name_en: str, name_fr: str | None = None, **extra: str) -> dict:
    return {
        "code": code,
        "category": "10000",
        "name_en": name_en,
        "name_fr": name_fr,
    } | extra


def test_last_online_wording_is_canonical_and_the_rest_are_names() -> None:
    [channel] = _merge_channels(
        [
            _row("11001", "Central Government", "Central Government"),
            _row("11001", "Central Government (donor govt.)", "Gouvernement central"),
        ],
        [_row("11001", "CENTRAL GOVERNMENT ", acronym="CG", acronym_fr="GC")],
    )
    assert channel["name"] == "Central Government (donor govt.)"
    # The repeated English name is not kept as a French one.
    assert list(channel["names"]) == [
        ("Central Government", "en"),
        ("Central Government (donor govt.)", "en"),
        ("Gouvernement central", "fr"),
        ("CENTRAL GOVERNMENT", "en"),
        ("CG", "en"),
        ("GC", "fr"),
    ]


def test_a_french_name_equal_to_the_english_one_is_kept_when_it_is_the_only_one() -> (
    None
):
    [channel] = _merge_channels([_row("21063", "CI Inc", "CI Inc")], [])
    assert list(channel["names"]) == [("CI Inc", "en"), ("CI Inc", "fr")]


def test_a_channel_only_in_the_workbook_is_kept() -> None:
    [channel] = _merge_channels([], [_row("99999", "New channel")])
    assert (channel["code"], channel["name"]) == ("99999", "New channel")


def test_extract_cleans_text_and_keeps_only_donor_codes(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    from scripts.data_maintenance.refresh_oecd_channels import _COLUMNS, extract

    workbook = openpyxl.Workbook()
    donors = workbook.active
    donors.title = "Donor"
    donors.append(["DonorCode", "DonorNameE", "Donor code"])
    donors.append([1, "Austria", 959])
    sheet = workbook.create_sheet("Channel code")
    sheet.append(["Updated January 2026"])
    sheet.append(list(_COLUMNS))
    sheet.append(
        [41114, 41100, "UN\xa0Dev ", "l\x92'effort \x96 a", "UNDP", "PNUD", 959]
    )
    sheet.append([42001, 42000, "Commission", None, "EC", "CE", 917])
    path = tmp_path / "codes.xlsx"
    workbook.save(path)

    first, second = extract(path)
    assert first == {
        "code": "41114",
        "category": "41100",
        "name_en": "UN Dev",
        "name_fr": "l'effort \N{EN DASH} a",
        "acronym": "UNDP",
        "acronym_fr": "PNUD",
        "provider": "959",
    }
    assert "provider" not in second
