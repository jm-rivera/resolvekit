"""Tests for _verify_yaml_freshness in verify_bundled_data.py.

``today`` is injected for determinism.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
import yaml

from scripts.release.verify_bundled_data import _verify_yaml_freshness


def _write_yaml(path: Path, date_key: str, date_value: object) -> None:
    """Write a YAML with generated_from[date_key] = date_value."""
    payload = {"generated_from": {date_key: date_value}}
    path.write_text(yaml.dump(payload))


def test_fresh_yaml_returns_no_message(tmp_path) -> None:
    yaml_file = tmp_path / "data.yaml"
    today = date(2026, 5, 26)
    recent = date(2026, 4, 1)  # 55 days old, limit 365
    _write_yaml(yaml_file, "my_date", recent.isoformat())

    result = _verify_yaml_freshness(
        yaml_file, date_key="my_date", max_age_days=365, today=today
    )

    assert result is None


def test_stale_yaml_returns_message(tmp_path) -> None:
    yaml_file = tmp_path / "data.yaml"
    today = date(2026, 5, 26)
    stale = date(2023, 1, 1)  # >3 years old, limit 1095 days
    _write_yaml(yaml_file, "oecd_query_date", stale.isoformat())

    result = _verify_yaml_freshness(
        yaml_file, date_key="oecd_query_date", max_age_days=1095, today=today
    )

    assert result is not None
    assert "oecd_query_date" in result


def test_stale_date_object_handled(tmp_path) -> None:
    """PyYAML reads an unquoted date as datetime.date, as in groups.yaml."""
    yaml_file = tmp_path / "groups.yaml"
    today = date(2026, 5, 26)
    bare_date = date(2024, 1, 1)  # >365 days old
    payload = {"generated_from": {"wikidata_query_date": bare_date}}
    yaml_file.write_text(yaml.dump(payload))

    loaded = yaml.safe_load(yaml_file.read_text())
    assert isinstance(loaded["generated_from"]["wikidata_query_date"], date)

    result = _verify_yaml_freshness(
        yaml_file, date_key="wikidata_query_date", max_age_days=365, today=today
    )

    assert result is not None
    assert "wikidata_query_date" in result


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(None, id="missing-file"),
        pytest.param("generated_from: [", id="unreadable-yaml"),
        pytest.param("generated_from: {other: 2026-01-01}", id="missing-key"),
        pytest.param("generated_from: {query_date: soon}", id="invalid-date"),
    ],
)
def test_file_without_a_date_raises(tmp_path: Path, content: str | None) -> None:
    yaml_file = tmp_path / "data.yaml"
    if content is not None:
        yaml_file.write_text(content)

    with pytest.raises(ValueError, match=r"data\.yaml"):
        _verify_yaml_freshness(
            yaml_file, date_key="query_date", max_age_days=1095, today=date(2026, 5, 26)
        )


def test_exactly_at_age_limit_is_fresh(tmp_path) -> None:
    yaml_file = tmp_path / "data.yaml"
    today = date(2026, 5, 26)
    max_age_days = 365
    boundary_date = date(2025, 5, 26)  # exactly 365 days ago
    _write_yaml(yaml_file, "query_date", boundary_date.isoformat())

    result = _verify_yaml_freshness(
        yaml_file, date_key="query_date", max_age_days=max_age_days, today=today
    )

    assert result is None


def test_one_day_over_limit_is_stale(tmp_path) -> None:
    yaml_file = tmp_path / "data.yaml"
    today = date(2026, 5, 26)
    max_age_days = 365
    # 366 days before today
    stale_date = date(2025, 5, 25)
    _write_yaml(yaml_file, "query_date", stale_date.isoformat())

    result = _verify_yaml_freshness(
        yaml_file, date_key="query_date", max_age_days=max_age_days, today=today
    )

    assert result is not None
