"""Fixtures for the data build tests."""

import pytest


@pytest.fixture(autouse=True)
def no_downloaded_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave out the names that a build downloads from CLDR and GeoNames."""
    monkeypatch.setattr(
        "resolvekit.calibration.adapters.multilingual_names.generate_name_rows",
        lambda *, store: [],
    )
    monkeypatch.setattr(
        "resolvekit.builder.country_geonames_aliases._build_iso2_to_entity",
        lambda db_path: {},
    )
