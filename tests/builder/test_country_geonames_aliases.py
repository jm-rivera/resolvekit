"""Tests for the GeoNames country aliases that a build adds."""

from __future__ import annotations

import sqlite3
import zipfile
from pathlib import Path

import pytest

from resolvekit.builder.country_geonames_aliases import (
    build_geonames_country_aliases_contribution,
)

_SCHEMA = """
CREATE TABLE entities (entity_id TEXT, entity_type TEXT, canonical_name_norm TEXT);
CREATE TABLE names (entity_id TEXT, lang TEXT, value_norm TEXT);
CREATE TABLE codes (entity_id TEXT, system TEXT, value TEXT);
INSERT INTO entities VALUES ('country/GBR', 'geo.country', 'united kingdom');
INSERT INTO names VALUES ('country/GBR', 'en', 'great britain');
INSERT INTO codes VALUES ('country/GBR', 'iso2', 'GB');
"""

_ALTERNATE_NAMES = [
    ("2635167", "en", "United Kingdom"),  # the canonical name
    ("2635167", "en", "Great Britain"),  # already a name
    ("2635167", "en", "Albion"),
    ("2635167", "link", "https://example.org/uk"),
    ("2635167", "ja", "\u30a4\u30ae\u30ea\u30b9"),  # not a target language
    ("9999999", "en", "Atlantis"),  # not a country
]


@pytest.fixture
def geonames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Serve small GeoNames files in place of the downloads, keyed by name."""
    files = {
        "countryInfo.txt": tmp_path / "countryInfo.txt",
        "alternateNames.zip": tmp_path / "alternateNames.zip",
    }
    files["countryInfo.txt"].write_text("\t".join(["GB", *[""] * 15, "2635167"]))
    with zipfile.ZipFile(files["alternateNames.zip"], "w") as zf:
        zf.writestr(
            "alternateNames.txt",
            "".join(
                f"1\t{gid}\t{lang}\t{name}\n" for gid, lang, name in _ALTERNATE_NAMES
            ),
        )

    def retrieve(*, url: str, **_: object) -> str:
        return str(files[url.rsplit("/", 1)[-1]])

    monkeypatch.setattr("pooch.retrieve", retrieve)
    return files


@pytest.fixture
def staging_db(tmp_path: Path) -> Path:
    path = tmp_path / "staging.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript(_SCHEMA)
    conn.close()
    return path


def test_adds_only_new_country_names(
    geonames: dict[str, Path], staging_db: Path
) -> None:
    contribution = build_geonames_country_aliases_contribution(staging_db)

    assert [(row["entity_id"], row["value"]) for row in contribution.names] == [
        ("country/GBR", "Albion")
    ]


def test_failed_download_raises(
    staging_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(**_: object) -> str:
        raise OSError("network down")

    monkeypatch.setattr("pooch.retrieve", fail)
    with pytest.raises(OSError, match="network down"):
        build_geonames_country_aliases_contribution(staging_db)


@pytest.mark.parametrize(
    ("name", "error"),
    [("countryInfo.txt", ValueError), ("alternateNames.zip", zipfile.BadZipFile)],
)
def test_unreadable_file_raises(
    geonames: dict[str, Path], staging_db: Path, name: str, error: type[Exception]
) -> None:
    geonames[name].write_text("# nothing")
    with pytest.raises(error):
        build_geonames_country_aliases_contribution(staging_db)
