"""Tests for the command that applies country names and codes to the pack."""

import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import yaml

from resolvekit import Resolver
from resolvekit.builder import formal_names
from resolvekit.builder.pipeline import enrich
from resolvekit.builder.pipeline.contribution import GraphContribution, name_row
from scripts.data_maintenance import refresh_country_names
from scripts.data_maintenance.refresh_country_names import apply

_PACK = Path("src/resolvekit/_data/geo/countries")


@pytest.fixture
def pack(tmp_path: Path) -> Path:
    return Path(
        shutil.copytree(
            _PACK,
            tmp_path / "countries",
            # SQLite deletes these when another test closes the database.
            ignore=shutil.ignore_patterns("*-wal", "*-shm"),
        )
    )


@pytest.fixture
def names_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[dict[str, Any]], None]]:
    """Return a function that replaces sections of the names file."""
    readers = [
        formal_names._load_names,
        formal_names._load_formal_overrides,
        formal_names._load_table_names,
        formal_names._load_multilingual_overrides,
        formal_names._load_whole_names,
    ]
    path = tmp_path / "formal_names.yaml"
    shipped = yaml.safe_load(formal_names._FORMAL_NAMES_YAML_PATH.read_text("utf-8"))

    def change(sections: dict[str, Any]) -> None:
        path.write_text(yaml.safe_dump(shipped | sections), encoding="utf-8")
        for read in readers:
            read.cache_clear()

    monkeypatch.setattr(formal_names, "_FORMAL_NAMES_YAML_PATH", path)
    yield change
    for read in readers:
        read.cache_clear()


def _names(folder: Path, entity_id: str) -> set[tuple[str, str]]:
    with closing(sqlite3.connect(folder / "entities.sqlite")) as db:
        rows = db.execute(
            "SELECT lang, value FROM names WHERE entity_id = ?", (entity_id,)
        )
        return set(rows)


def _files(folder: Path) -> dict[str, bytes]:
    # Another test may have the database open, which leaves files beside it.
    return {
        path.name: path.read_bytes()
        for path in folder.iterdir()
        if path.suffix in {".sqlite", ".json", ".dict"}
    }


def test_the_shipped_pack_does_not_change(pack: Path) -> None:
    apply(pack)
    assert _files(pack) == _files(_PACK)


def test_a_listed_code_replaces_the_one_in_the_pack(
    pack: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(enrich.COUNTRY_CODES, "country/MMR", {"itulettercode": "MMR"})
    apply(pack)
    with closing(sqlite3.connect(pack / "entities.sqlite")) as db:
        codes = db.execute(
            "SELECT value FROM codes"
            " WHERE entity_id = 'country/MMR' AND system = 'itulettercode'"
        ).fetchall()
    assert codes == [("MMR",)]


def test_an_unknown_country_is_refused(
    pack: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(enrich.COUNTRY_CODES, "country/SDS", {"iso2": "SS"})
    with pytest.raises(ValueError, match="country/SDS"):
        apply(pack)
    assert _files(pack) == _files(_PACK)


def test_a_removed_name_leaves_the_pack_with_its_the_form(
    pack: Path, names_file: Callable[[dict[str, Any]], None]
) -> None:
    names_file(
        {
            "overrides": {},
            "removed_names": {
                "ATG": {"en": ["Antigua"]},
                "MMR": {"es": ["Myanmar (Birmania)"]},
            },
        }
    )
    apply(pack)
    left = _names(pack, "country/ATG")
    assert ("en", "Antigua and Barbuda") in left
    assert not {("en", "Antigua"), ("en", "the Antigua")} & left
    # Italian has the same name.
    myanmar = _names(pack, "country/MMR")
    assert ("it", "Myanmar (Birmania)") in myanmar
    assert ("es", "Myanmar (Birmania)") not in myanmar


@pytest.mark.parametrize(
    "sections",
    [
        {"removed_names": {"KEN": {"en": ["Kenya"]}}},
        {"removed_names": {"ATG": {"en": ["antigua"]}}},
        {"removed_names": {"ZAF": {"ru": ["ЮАР"]}}},
        {"table_names": {"KNE": ["Kenya Rep."]}},
    ],
    ids=["shown", "listed", "listed in a language", "unknown country"],
)
def test_a_wrong_entry_of_the_names_file_is_refused(
    pack: Path,
    names_file: Callable[[dict[str, Any]], None],
    sections: dict[str, Any],
) -> None:
    names_file(sections)
    with pytest.raises(ValueError, match=r"KEN|ATG|ZAF|KNE"):
        apply(pack)
    assert _files(pack) == _files(_PACK)


def test_a_preferred_name_replaces_the_one_in_the_pack(
    pack: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The pack has "Kenia", which normalizes to the same text.
    row = name_row(
        "country/KEN", "KENIA", value_norm="kenia", lang="es", is_preferred=1
    )
    monkeypatch.setattr(
        refresh_country_names,
        "build_multilingual_names_contribution",
        lambda _: GraphContribution(names=[row]),
    )
    apply(pack)
    assert _files(pack) == _files(_PACK)
    apply(pack, cldr=True)
    with Resolver.from_datapacks(datapack_paths=[pack]) as resolver:
        assert resolver.resolve("KEN", to="name:es") == "KENIA"
        # The names preferred in other languages do not come before the rest.
        assert resolver.resolve("ASM", to="name:alias") == "American Samoa"
