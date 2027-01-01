from __future__ import annotations

import hashlib
import json
import logging
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pooch
import pytest

from resolvekit.calibration.adapters.cldr import CLDR_VERSION, cldr_generate_geo_pairs
from resolvekit.calibration.adapters.geonames import (
    COUNTRY_INFO_URL,
    _parse_row,
    download_geonames,
)
from resolvekit.calibration.adapters.multilingual_names import (
    EXTENDED_LANGUAGES,
    UN_OFFICIAL_LANGUAGES,
    generate_name_rows,
    multilingual_generate_geo_pairs,
)


def _make_mock_store(mapping: dict[tuple[str, str], list[str]]) -> MagicMock:
    """Build a mock EntityStore where lookup_code uses ``mapping``."""
    store = MagicMock()

    def lookup_code(system: str, value: str) -> list[str]:
        return mapping.get((system, value), [])

    store.lookup_code.side_effect = lookup_code
    return store


@pytest.mark.integration
def test_cldr_adapter_generate_pairs_mock(tmp_path: Path) -> None:
    """Mock CLDR JSON files in a zip and verify output format + ISO mapping."""
    zip_path = tmp_path / "cldr-fixture.zip"
    territories_data = {
        "main": {
            "en": {
                "localeDisplayNames": {
                    "territories": {
                        "US": "United States",
                        "FR": "France",
                        "001": "World",  # numeric, so skipped
                        "US-alt-short": "US",  # alt variant, so skipped
                    }
                }
            }
        }
    }
    inner_path = f"cldr-json-{CLDR_VERSION}/cldr-json/cldr-localenames-full/main/en/territories.json"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(inner_path, json.dumps(territories_data))

    store = _make_mock_store(
        {
            ("iso2", "us"): ["country/USA"],
            ("iso2", "fr"): ["country/FRA"],
        }
    )

    with patch("resolvekit.calibration.adapters.cldr._download", return_value=zip_path):
        examples = cldr_generate_geo_pairs(store=store, languages=["en"])

    query_texts = {e.query_text for e in examples}
    entity_ids = {e.expected_entity_id for e in examples}

    assert "United States" in query_texts
    assert "France" in query_texts
    assert "World" not in query_texts
    assert "US" not in query_texts

    assert "country/USA" in entity_ids
    assert "country/FRA" in entity_ids

    for ex in examples:
        assert ex.source_adapter == "cldr"
        assert ex.domain == "geo"
        assert ex.raw_score is None
        assert ex.label is None


@pytest.mark.integration
def test_geonames_adapter_parse_line() -> None:
    """Unit test for GeoNames TSV row parsing via module-level _parse_row."""
    store = _make_mock_store({("iso2", "gb"): ["country/GBR"]})
    geonameid_to_iso2 = {"2635167": "gb"}
    languages: frozenset[str] = frozenset(["en", "zh"])

    # A valid English row reaches the entity through geonameId then iso2
    row = ["1234", "2635167", "en", "United Kingdom", "1", "", "", "", "", ""]
    result = _parse_row(row, store, geonameid_to_iso2, languages)
    assert result is not None
    assert result.query_text == "United Kingdom"
    assert result.expected_entity_id == "country/GBR"
    assert result.source_adapter == "geonames"
    assert result.domain == "geo"

    row_link = [
        "5678",
        "2635167",
        "link",
        "https://en.wikipedia.org/wiki/UK",
        "",
        "",
        "",
        "",
        "",
        "",
    ]
    assert _parse_row(row_link, store, geonameid_to_iso2, languages) is None

    row_iata = ["9012", "2635167", "iata", "LHR", "", "", "", "", "", ""]
    assert _parse_row(row_iata, store, geonameid_to_iso2, languages) is None

    row_unknown = ["9999", "9999999", "en", "Atlantis", "", "", "", "", "", ""]
    assert _parse_row(row_unknown, store, geonameid_to_iso2, languages) is None

    # Chinese is in our explicit language set so it's accepted
    row_zh = ["4444", "2635167", "zh", "英国", "", "", "", "", "", ""]
    assert _parse_row(row_zh, store, geonameid_to_iso2, languages) is not None

    # Hindi is not in the language set, so it is filtered out
    row_hi = ["6666", "2635167", "hi", "यूनाइटेड किंगडम", "", "", "", "", "", ""]
    assert _parse_row(row_hi, store, geonameid_to_iso2, languages) is None

    # languages=None means accept all
    row_ja = ["5555", "2635167", "ja", "イギリス", "", "", "", "", "", ""]
    assert _parse_row(row_ja, store, geonameid_to_iso2, None) is not None


@pytest.mark.integration
def test_adapter_skips_unmapped_entities(tmp_path: Path) -> None:
    """cldr_generate_geo_pairs skips entries where store.lookup_code returns []."""
    store = _make_mock_store({})

    zip_path = tmp_path / "cldr-fixture.zip"
    territories_data = {
        "main": {
            "en": {
                "localeDisplayNames": {
                    "territories": {
                        "XX": "Unknown Land",
                    }
                }
            }
        }
    }
    inner_path = f"cldr-json-{CLDR_VERSION}/cldr-json/cldr-localenames-full/main/en/territories.json"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(inner_path, json.dumps(territories_data))

    with patch("resolvekit.calibration.adapters.cldr._download", return_value=zip_path):
        examples = cldr_generate_geo_pairs(store=store, languages=["en"])

    assert examples == []


def _build_multilingual_zip(zip_path: Path) -> None:
    """Materialize a multi-language CLDR zip for testing."""
    territories_by_lang = {
        "de": {
            "DE": "Deutschland",
            "US": "Vereinigte Staaten",
            "US-alt-short": "USA",
            "GB": "Vereinigtes Königreich",
            "GB-alt-short": "UK",
            "GB-alt-variant": "UK (variant — should be skipped)",
            "HK": "Sonderverwaltungsregion Hongkong",
            "HK-alt-short": "Hongkong",
            "001": "Welt",  # numeric, so skipped
            "ZZ": "Unbekannte Region",  # unmappable, as the store returns []
        },
        "ar": {
            "DE": "ألمانيا",
            "US": "الولايات المتحدة",
        },
        "zh": {
            "DE": "德国",
            "US": "美国",
        },
        "zh-Hant": {
            "US": "美國",
            "HK": "中國香港特別行政區",
            "HK-alt-short": "香港",
        },
        "zh-Hant-HK": {"US": "美國"},
    }
    with zipfile.ZipFile(zip_path, "w") as zf:
        for lang, territories in territories_by_lang.items():
            inner = (
                f"cldr-json-{CLDR_VERSION}/cldr-json/cldr-localenames-full/"
                f"main/{lang}/territories.json"
            )
            payload = {
                "main": {
                    lang: {"localeDisplayNames": {"territories": territories}},
                },
            }
            zf.writestr(inner, json.dumps(payload))


@pytest.mark.integration
def test_multilingual_names_generate_rows_with_alt_short(tmp_path: Path) -> None:
    """generate_name_rows emits ingestion-ready rows for de/ar/zh including short variants."""
    zip_path = tmp_path / "cldr-fixture.zip"
    _build_multilingual_zip(zip_path)

    store = _make_mock_store(
        {
            ("iso2", "de"): ["country/DEU"],
            ("iso2", "us"): ["country/USA"],
            ("iso2", "gb"): ["country/GBR"],
            ("iso2", "hk"): ["country/HKG"],
        }
    )

    with patch(
        "resolvekit.calibration.adapters.multilingual_names._download_cldr",
        return_value=zip_path,
    ):
        rows = generate_name_rows(store=store, languages=["de", "ar", "zh"])

    by_lang: dict[str, list[dict]] = {}
    for r in rows:
        by_lang.setdefault(r["lang"], []).append(r)

    de_values = {r["value"] for r in by_lang["de"]}
    assert "Deutschland" in de_values
    assert "Vereinigte Staaten" in de_values
    assert "USA" in de_values
    assert "UK" in de_values
    assert "Welt" not in de_values
    assert "Unbekannte Region" not in de_values
    assert all("variant — should be skipped" not in v for v in de_values)

    ar_values = {r["value"] for r in by_lang["ar"]}
    assert "ألمانيا" in ar_values
    assert "الولايات المتحدة" in ar_values

    zh_values = {r["value"] for r in by_lang["zh"]}
    assert "德国" in zh_values
    # Only the name to show has the script, so that "name:zh:Hant" gives it.
    traditional = {(r["value"], r["script"]) for r in by_lang["zh"][2:]}
    assert traditional == {
        ("美國", "Hant"),
        ("美國", ""),
        ("香港", "Hant"),
        ("中國香港特別行政區", ""),
    }

    # Schema sanity: required SQLite columns are populated.
    for r in rows:
        assert r["name_kind"] == "alias"
        others = {"USA", "UK", "Sonderverwaltungsregion Hongkong"}
        others |= {"美國", "香港", "中國香港特別行政區"}
        assert r["is_preferred"] == (r["value"] not in others)
        assert r["entity_id"].startswith("country/")
        assert r["lang"] in {"de", "ar", "zh"}
        assert r["value_norm"]  # never empty
        if r["lang"] == "ar":
            assert r["script"] == "Arab"
        elif r["lang"] == "zh" and r["value"] not in others:
            assert r["script"] == "Hans"
        elif r["lang"] == "zh":
            assert r["script"] in {"Hant", ""}
        else:
            assert r["script"] == ""


@pytest.mark.integration
def test_multilingual_names_short_variants_disabled(tmp_path: Path) -> None:
    """include_short_variants=False suppresses ``-alt-short`` entries."""
    zip_path = tmp_path / "cldr-fixture.zip"
    _build_multilingual_zip(zip_path)

    store = _make_mock_store(
        {
            ("iso2", "de"): ["country/DEU"],
            ("iso2", "us"): ["country/USA"],
            ("iso2", "gb"): ["country/GBR"],
        }
    )

    with patch(
        "resolvekit.calibration.adapters.multilingual_names._download_cldr",
        return_value=zip_path,
    ):
        rows = generate_name_rows(
            store=store,
            languages=["de"],
            include_short_variants=False,
        )

    values = {r["value"] for r in rows}
    assert "Vereinigte Staaten" in values
    assert "USA" not in values
    assert "UK" not in values


@pytest.mark.integration
def test_multilingual_names_iso3_fallback(tmp_path: Path) -> None:
    """Entities missing iso2 (Kosovo, South Sudan) are reachable via iso3 fallback."""
    zip_path = tmp_path / "cldr-fixture.zip"
    territories = {
        "main": {
            "de": {
                "localeDisplayNames": {
                    "territories": {
                        "XK": "Kosovo",
                        "SS": "Südsudan",
                    }
                }
            }
        }
    }
    inner = f"cldr-json-{CLDR_VERSION}/cldr-json/cldr-localenames-full/main/de/territories.json"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(inner, json.dumps(territories))

    # Store has these only by iso3, as the bundled data does.
    store = _make_mock_store(
        {
            ("iso3", "xkx"): ["country/XKS"],
            ("iso3", "ssd"): ["country/SSD"],
        }
    )

    with patch(
        "resolvekit.calibration.adapters.multilingual_names._download_cldr",
        return_value=zip_path,
    ):
        rows = generate_name_rows(store=store, languages=["de"])

    by_entity = {r["entity_id"]: r for r in rows}
    assert by_entity["country/XKS"]["value"] == "Kosovo"
    assert by_entity["country/SSD"]["value"] == "Südsudan"


@pytest.mark.integration
def test_multilingual_names_adapter_emits_pairs(tmp_path: Path) -> None:
    """multilingual_generate_geo_pairs wraps generate_name_rows as LabeledExamples."""
    zip_path = tmp_path / "cldr-fixture.zip"
    _build_multilingual_zip(zip_path)

    store = _make_mock_store(
        {
            ("iso2", "de"): ["country/DEU"],
            ("iso2", "us"): ["country/USA"],
            ("iso2", "gb"): ["country/GBR"],
        }
    )

    with patch(
        "resolvekit.calibration.adapters.multilingual_names._download_cldr",
        return_value=zip_path,
    ):
        examples = multilingual_generate_geo_pairs(store=store, languages=["de"])

    assert examples
    expected_ids = {"country/DEU", "country/USA", "country/GBR"}
    assert {e.expected_entity_id for e in examples} <= expected_ids

    for ex in examples:
        assert ex.source_adapter == "multilingual_names"
        assert ex.domain == "geo"
        assert ex.raw_score is None
        assert ex.label is None


def test_multilingual_languages_constants_match_un_official() -> None:
    """UN-official set is the documented six languages."""
    assert UN_OFFICIAL_LANGUAGES == ("en", "es", "fr", "ru", "zh", "ar")
    assert set(UN_OFFICIAL_LANGUAGES).issubset(set(EXTENDED_LANGUAGES))
    assert "de" in EXTENDED_LANGUAGES


@pytest.mark.parametrize(
    "generate",
    [cldr_generate_geo_pairs, multilingual_generate_geo_pairs, generate_name_rows],
)
def test_cldr_failed_download_raises(generate) -> None:
    with (
        patch("pooch.retrieve", side_effect=OSError("network down")),
        pytest.raises(OSError, match="network down"),
    ):
        generate(store=_make_mock_store({}), languages=["de"])


@pytest.mark.parametrize("generate", [cldr_generate_geo_pairs, generate_name_rows])
def test_cldr_missing_language_raises(tmp_path: Path, generate) -> None:
    zip_path = tmp_path / "cldr-fixture.zip"
    _build_multilingual_zip(zip_path)

    with (
        patch("pooch.retrieve", return_value=str(zip_path)),
        pytest.raises(KeyError, match="main/it/"),
    ):
        generate(store=_make_mock_store({}), languages=["de", "it"])


def test_download_geonames_reuses_the_cached_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def no_network(*_: object, **__: object) -> None:
        raise OSError("no network in this test")

    monkeypatch.setattr("pooch.core.stream_download", no_network)
    cached = tmp_path / pooch.utils.unique_file_name(COUNTRY_INFO_URL)
    cached.write_text("any content")

    with caplog.at_level(logging.INFO):
        paths = [download_geonames(COUNTRY_INFO_URL, tmp_path) for _ in range(2)]

    assert paths == [cached, cached]
    assert caplog.text.count(hashlib.sha256(b"any content").hexdigest()) == 1
