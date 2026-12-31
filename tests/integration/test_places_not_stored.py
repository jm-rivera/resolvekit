"""Corrections of towns, whose list is never complete."""

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from resolvekit import Resolver

TOWNS = (
    "Alsfeld",
    "Arion Township",
    "'s-Hertogenbosch",
    "Barcelona",
    "Karlsruhe",
    "Piñeiró",
)


@pytest.fixture(scope="module")
def towns(geo_test_datapack: Path, tmp_path_factory: pytest.TempPathFactory):
    path = tmp_path_factory.mktemp("towns") / "pack"
    shutil.copytree(geo_test_datapack, path)
    names = [(f"city/{name}", name, name.casefold()) for name in TOWNS]
    with sqlite3.connect(path / "entities.sqlite") as store:
        store.executemany(
            "INSERT INTO entities VALUES (?, 'geo.city', ?, ?, NULL, NULL)", names
        )
        store.executemany(
            "INSERT INTO names VALUES (?, 'canonical', ?, ?, 'en', 1)", names
        )
        store.executemany(
            "INSERT INTO names_fts VALUES (?, ?)", [(id_, n) for id_, _, n in names]
        )
    store.close()
    terms = [name for _, _, name in names] + ["united states", "united kingdom"]
    (path / "symspell.dict").write_text(
        "".join(f"{term}\t1\n" for term in terms), encoding="utf-8"
    )
    metadata = json.loads((path / "metadata.json").read_text())
    metadata["artifacts"] = {"symspell": "symspell.dict"}
    (path / "metadata.json").write_text(json.dumps(metadata))
    with Resolver.from_datapacks(datapack_paths=[path]) as resolver:
        yield resolver


@pytest.mark.parametrize(
    ("text", "expected", "first"),
    [
        # Two wrong letters, and the first letter is one of them.
        ("Karlsfeld", None, "Alsfeld"),
        ("Marion Township", "Arion Township", "Arion Township"),
        # An apostrophe is no letter.
        ("s-Hertogenbosh", "'s-Hertogenbosch", "'s-Hertogenbosch"),
        ("Barcelna", "Barcelona", "Barcelona"),
        ("Arcelona", "Barcelona", "Barcelona"),
        ("Karlsrhuee", "Karlsruhe", "Karlsruhe"),
        # Only an accent is missing.
        ("Piñeiro", "Piñeiró", "Piñeiró"),
        # The list of countries is complete.
        ("Nuited Statess", "country/USA", "country/USA"),
    ],
)
def test_a_town_that_may_not_be_stored_is_not_corrected(towns, text, expected, first):
    result = towns.resolve(text)
    stored = {name: f"city/{name}" for name in TOWNS}
    assert result.entity_id == stored.get(expected, expected)
    listed = result.entity_id or result.candidates[0].entity_id
    assert listed == stored.get(first, first)
    (row,) = towns.bulk([text], to=None).source
    assert row.entity_id == result.entity_id
