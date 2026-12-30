"""Tests for benchmarks.build.geonames.build().

The download is mocked by URL. Zip and CSV parsing run against fixture data.
"""

from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from benchmarks.build.sources.geonames import COUNTRY_INFO_URL, GEONAMES_URL, build
from resolvekit._core.model import EntityRecord
from tests.conftest import MockEntityStore


def _build_geonames_zip(tmp_path: Path, tsv_rows: list[list[str]]) -> Path:
    """Write alternateNames zip containing alternateNames.txt with ``tsv_rows``."""
    zip_path = tmp_path / "alternateNames.zip"
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter="\t", lineterminator="\n")
    writer.writerows(tsv_rows)
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("alternateNames.txt", buf.getvalue())
    return zip_path


def _build_country_info_file(tmp_path: Path, rows: list[tuple[str, str]]) -> Path:
    """Write a minimal countryInfo.txt where each row is (iso2, geoname_id).

    The real file has 19 tab-separated columns; col[0]=iso2, col[16]=geoname_id.
    """
    path = tmp_path / "countryInfo.txt"
    lines = ["# comment line\n"]
    for iso2, geoname_id in rows:
        cols = [""] * 19
        cols[0] = iso2
        cols[16] = geoname_id
        lines.append("\t".join(cols) + "\n")
    path.write_text("".join(lines), encoding="utf-8")
    return path


def _make_download_side_effect(alt_zip: Path, country_info: Path):
    """Return a download stub keyed on the ``url`` argument."""

    def _download(url: str, cache_dir: Path | None) -> Path:
        if url == GEONAMES_URL:
            return alt_zip
        if url == COUNTRY_INFO_URL:
            return country_info
        raise ValueError(f"Unexpected URL: {url}")

    return _download


def _make_gbr_store() -> MockEntityStore:
    """MockEntityStore where iso2 'gb' is country/GBR, 'United Kingdom'."""
    return MockEntityStore(
        entities={
            "country/GBR": EntityRecord(
                entity_id="country/GBR",
                entity_type="geo.country",
                canonical_name="United Kingdom",
                canonical_name_norm="united kingdom",
            ),
        },
        codes={("iso2", "gb"): ["country/GBR"]},
    )


def test_build_canonical_alias_casenoise(tmp_path: Path) -> None:
    """Category, difficulty and capabilities for a canonical, alias and case-noise row."""
    # geonameId 2635167 is iso2 'gb'
    # alternateNames TSV: [altNameId, geonameId, isolanguage, alternateName, isPreferredName, ...]
    tsv_rows = [
        [
            "1",
            "2635167",
            "en",
            "United Kingdom",
            "1",
            "",
            "",
            "",
            "",
            "",
        ],  # canonical
        ["2", "2635167", "en", "Great Britain", "", "", "", "", "", ""],  # alias
        [
            "3",
            "2635167",
            "en",
            "UK BRITAIN",
            "",
            "",
            "",
            "",
            "",
            "",
        ],  # case_noise
    ]
    zip_path = _build_geonames_zip(tmp_path, tsv_rows)
    country_info = _build_country_info_file(tmp_path, [("GB", "2635167")])
    store = _make_gbr_store()

    side_effect = _make_download_side_effect(zip_path, country_info)
    with patch(
        "benchmarks.build.sources.geonames.download_geonames", side_effect=side_effect
    ):
        rows = build(store=store, languages=["en"])

    by_query = {r.text: r for r in rows}
    assert set(by_query.keys()) == {"United Kingdom", "Great Britain", "UK BRITAIN"}

    canonical = by_query["United Kingdom"]
    assert canonical.category == "canonical"
    assert canonical.difficulty == "easy"
    assert canonical.capabilities == ()  # en, canonical

    alias = by_query["Great Britain"]
    assert alias.category == "alias"
    assert alias.difficulty == "medium"
    assert alias.capabilities == ("alias",)  # en, alias

    case_noise = by_query["UK BRITAIN"]
    assert case_noise.category == "case_noise"
    assert case_noise.difficulty == "medium"
    assert case_noise.capabilities == ("case_noise", "alias")


def test_build_skips_isolanguages(tmp_path: Path) -> None:
    tsv_rows = [
        [
            "1",
            "2635167",
            "link",
            "https://en.wikipedia.org/wiki/UK",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        ["2", "2635167", "iata", "LHR", "", "", "", "", "", ""],
    ]
    zip_path = _build_geonames_zip(tmp_path, tsv_rows)
    country_info = _build_country_info_file(tmp_path, [("GB", "2635167")])
    store = _make_gbr_store()

    side_effect = _make_download_side_effect(zip_path, country_info)
    with patch(
        "benchmarks.build.sources.geonames.download_geonames", side_effect=side_effect
    ):
        rows = build(store=store, languages=["en"])

    assert rows == []


def test_build_language_filter(tmp_path: Path) -> None:
    """The benchmark defaults to four languages, fewer than calibration uses."""
    tsv_rows = [
        ["1", "2635167", "en", "United Kingdom", "1", "", "", "", "", ""],
        ["2", "2635167", "zh", "英国", "", "", "", "", "", ""],
    ]
    zip_path = _build_geonames_zip(tmp_path, tsv_rows)
    country_info = _build_country_info_file(tmp_path, [("GB", "2635167")])
    store = _make_gbr_store()

    side_effect = _make_download_side_effect(zip_path, country_info)
    with patch(
        "benchmarks.build.sources.geonames.download_geonames", side_effect=side_effect
    ):
        rows = build(store=store)

    queries = {r.text for r in rows}
    assert "United Kingdom" in queries
    assert "英国" not in queries


def test_build_raises_when_countryinfo_has_no_countries(tmp_path: Path) -> None:
    tsv_rows = [["1", "2635167", "en", "United Kingdom", "", "", "", "", "", ""]]
    zip_path = _build_geonames_zip(tmp_path, tsv_rows)
    country_info = tmp_path / "countryInfo.txt"
    country_info.write_text("# no data\n", encoding="utf-8")
    store = _make_gbr_store()

    side_effect = _make_download_side_effect(zip_path, country_info)
    with (
        patch(
            "benchmarks.build.sources.geonames.download_geonames",
            side_effect=side_effect,
        ),
        pytest.raises(ValueError, match=r"countryInfo\.txt"),
    ):
        build(store=store, languages=["en"])


def test_build_raises_on_broken_zip(tmp_path: Path) -> None:
    zip_path = tmp_path / "alternateNames.zip"
    zip_path.write_bytes(b"not a zip")
    country_info = _build_country_info_file(tmp_path, [("GB", "2635167")])

    side_effect = _make_download_side_effect(zip_path, country_info)
    with (
        patch(
            "benchmarks.build.sources.geonames.download_geonames",
            side_effect=side_effect,
        ),
        pytest.raises(zipfile.BadZipFile),
    ):
        build(store=_make_gbr_store(), languages=["en"])


def test_build_respects_limit(tmp_path: Path) -> None:
    tsv_rows = [
        ["1", "2635167", "en", "United Kingdom", "", "", "", "", "", ""],
        ["2", "2635167", "en", "Great Britain", "", "", "", "", "", ""],
    ]
    zip_path = _build_geonames_zip(tmp_path, tsv_rows)
    country_info = _build_country_info_file(tmp_path, [("GB", "2635167")])
    store = _make_gbr_store()

    side_effect = _make_download_side_effect(zip_path, country_info)
    with patch(
        "benchmarks.build.sources.geonames.download_geonames", side_effect=side_effect
    ):
        rows = build(store=store, languages=["en"], limit=1)

    assert len(rows) == 1


def test_build_raises_on_download_failure() -> None:
    with (
        patch("pooch.retrieve", side_effect=OSError("network down")),
        pytest.raises(OSError, match="network down"),
    ):
        build(store=_make_gbr_store(), languages=["en"])
