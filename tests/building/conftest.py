"""Fixtures for the data build tests."""

import zipfile
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def geonames_files(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Return GeoNames files with one country and no alternate names, by file name."""
    folder = tmp_path_factory.mktemp("geonames")
    country_info = folder / "countryInfo.txt"
    country_info.write_text("\t".join(["GB", *[""] * 15, "2635167"]))
    alternate_names = folder / "alternateNames.zip"
    with zipfile.ZipFile(alternate_names, "w") as zf:
        zf.writestr("alternateNames.txt", "")
    return {path.name: path for path in (country_info, alternate_names)}


@pytest.fixture(autouse=True)
def no_downloaded_names(
    monkeypatch: pytest.MonkeyPatch, geonames_files: dict[str, Path]
) -> None:
    """Leave out the names that a build downloads from CLDR and GeoNames."""
    monkeypatch.setattr(
        "resolvekit.calibration.adapters.multilingual_names.generate_name_rows",
        lambda *, store: [],
    )
    monkeypatch.setattr(
        "pooch.retrieve",
        lambda *, url, **_: str(geonames_files[url.rsplit("/", 1)[-1]]),
    )
