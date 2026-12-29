"""Extract the channels of delivery from the OECD's DAC and CRS code workbook.

Writes ``src/resolvekit/builder/data/oecd_channels.yaml`` from the "Channel code"
sheet. The workbook has what the online code list in ``oecd_dac.yaml`` leaves out:
French acronyms, most French names, and the donor code of the channels that are
also donors. Run ``scripts.build.build_organizations`` afterwards.

The workbook is a download, so run this isolated from the current directory::

    python -I scripts/data_maintenance/refresh_oecd_channels.py DAC-CRS-CODES.xlsx

Needs ``openpyxl`` and the ``data`` extra.
"""

from __future__ import annotations

import argparse
import datetime
import re
from pathlib import Path
from typing import Any

import openpyxl
import yaml

from resolvekit.builder.oecd_dac import _OECD_CHANNELS_YAML
from resolvekit.builder.utils import sha256_file

_SOURCE_URL = "https://webfs.oecd.org/oda/DataCollection/Resources/DAC-CRS-CODES.xlsx"
_CHANNEL_SHEET = "Channel code"
_DONOR_SHEET = "Donor"

# Sheet header -> key in the extracted row.
_COLUMNS = {
    "Channel ID": "code",
    "Channel Parent Category": "category",
    "Full Name (English)": "name_en",
    "Full Name (French)": "name_fr",
    "Acronym (ENG)": "acronym",
    "Acronym (FR)": "acronym_fr",
    "DAC 2a/3a Row": "provider",
}

_HEADER = """\
# OECD channels of delivery, extracted from the DAC and CRS code workbook.
#
# Written by scripts/data_maintenance/refresh_oecd_channels.py. Do not edit.
#
# Source: OECD Development Assistance Committee (DAC). Only codes, names and the
# links between codes are stored here, not the workbook. src/resolvekit/NOTICE.md
# has the terms. The workbook itself states no licence.
#
# `category` is the parent channel. `provider` is the "DAC 2a/3a Row" of the
# channel, kept only when the workbook's donor lists have that code. The workbook
# does not mark any channel as withdrawn.
"""


def _clean(value: object) -> str | None:
    """Return a cell as tidy text, or None when it is empty."""
    if value is None:
        return None
    # Some French cells hold Windows-1252 punctuation as C1 control characters.
    text = re.sub(
        "[\x80-\x9f]",
        lambda match: match[0].encode("latin-1").decode("cp1252", "ignore"),
        str(value),
    )
    text = text.replace("\N{RIGHT SINGLE QUOTATION MARK}'", "'").replace(
        "\N{NON-BREAKING HYPHEN}", "-"
    )
    return " ".join(text.split()) or None


def extract(workbook_path: Path) -> list[dict[str, str]]:
    """Return one row per channel in the workbook, sorted by code."""
    workbook = openpyxl.load_workbook(workbook_path, read_only=True, data_only=True)
    donors = _donor_codes(workbook[_DONOR_SHEET])
    cells = workbook[_CHANNEL_SHEET].iter_rows(values_only=True)
    header = next(row for row in cells if "Channel ID" in row)
    positions = {key: header.index(name) for name, key in _COLUMNS.items()}

    rows: dict[str, dict[str, str]] = {}
    for cell in cells:
        row = {key: _clean(cell[position]) for key, position in positions.items()}
        code = row["code"]
        if code is None:
            continue
        if code in rows or row["category"] is None or row["name_en"] is None:
            raise ValueError(f"Unexpected channel row: {row}")
        if row["provider"] not in donors:
            row["provider"] = None
        rows[code] = {key: value for key, value in row.items() if value is not None}
    return [rows[code] for code in sorted(rows)]


def _donor_codes(sheet: Any) -> set[str]:
    """Return the codes of the donor lists, which stand side by side in one sheet."""
    rows = sheet.iter_rows(values_only=True)
    header = next(row for row in rows if "DonorCode" in row)
    columns = [
        i for i, name in enumerate(header) if name in ("DonorCode", "Donor code")
    ]
    return {str(row[i]) for row in rows for i in columns if row[i] is not None}


def render(rows: list[dict[str, str]], *, source: dict[str, str]) -> str:
    """Return the YAML document, with one channel to a line."""
    head = yaml.safe_dump(
        {"version": 1, "generated_from": source}, allow_unicode=True, sort_keys=False
    )
    lines = [
        "- "
        + yaml.safe_dump(
            row,
            allow_unicode=True,
            default_flow_style=True,
            sort_keys=False,
            width=float("inf"),
        )
        for row in rows
    ]
    return f"{_HEADER}{head}channels:\n{''.join(lines)}"


def _edition(workbook_path: Path) -> str:
    """Return the sheet's own edition line, such as "Updated January 2026"."""
    workbook = openpyxl.load_workbook(workbook_path, read_only=True, data_only=True)
    for row in workbook[_CHANNEL_SHEET].iter_rows(max_row=6, values_only=True):
        for value in row:
            if isinstance(value, str) and value.startswith("Updated "):
                return value.removeprefix("Updated ")
    raise ValueError("The channel sheet has no edition line")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path, help="Downloaded DAC-CRS-CODES.xlsx")
    parser.add_argument(
        "--retrieved",
        default=datetime.date.today().isoformat(),
        help="Download date (default: today)",
    )
    arguments = parser.parse_args()
    channels = extract(arguments.workbook)
    _OECD_CHANNELS_YAML.write_text(
        render(
            channels,
            source={
                "source_url": _SOURCE_URL,
                "sheet": _CHANNEL_SHEET,
                "edition": _edition(arguments.workbook),
                "retrieved": arguments.retrieved,
                "sha256": sha256_file(arguments.workbook),
            },
        ),
        encoding="utf-8",
    )
    print(f"{len(channels)} channels written to {_OECD_CHANNELS_YAML}")
