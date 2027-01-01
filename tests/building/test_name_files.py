"""The index of the names of a pack, from a file that came with it or from the cache."""

import json
import shutil
from contextlib import closing
from importlib.resources import files
from pathlib import Path
from weakref import WeakValueDictionary

import pytest

from resolvekit import Resolver
from resolvekit._core.engine import name_index
from resolvekit._core.store import SQLiteEntityStore
from resolvekit.builder.name_files import NAMES_FILE, write_name_file
from resolvekit.builder.utils import sha256_file

COUNTRIES = Path(str(files("resolvekit"))) / "_data" / "geo" / "countries"
TEXTS = ["France", "Germny", "Korea", "Ivory Coast", "Zzyzx"]


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    folder = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(folder))
    return folder / "names"


@pytest.fixture
def pack(tmp_path):
    folder = tmp_path / "countries"
    shutil.copytree(COUNTRIES, folder)
    write_name_file(folder / "entities.sqlite", folder / NAMES_FILE, beside=[])
    metadata = json.loads((folder / "metadata.json").read_text())
    metadata["artifacts"] = {"names": NAMES_FILE}
    metadata["checksums"]["names"] = sha256_file(folder / NAMES_FILE)
    (folder / "metadata.json").write_text(json.dumps(metadata))
    return folder


def _answers(resolver):
    return [
        (found.entity_id, found.score, [c.entity_id for c in found.candidates])
        for found in map(resolver.resolve, TEXTS)
    ]


def _expected():
    with Resolver.from_datapacks(datapack_paths=[COUNTRIES], warm=False) as resolver:
        return _answers(resolver)


def _forget_open_indexes(monkeypatch):
    """Let a resolver open its index, as in a new process."""
    monkeypatch.setattr(name_index, "_shared", WeakValueDictionary())


def _forbid_builds(monkeypatch):
    _forget_open_indexes(monkeypatch)

    def fail(self):
        raise AssertionError("The names were read from the database")

    monkeypatch.setattr(SQLiteEntityStore, "all_entity_ids", fail)


def test_a_later_resolver_reads_the_kept_index(monkeypatch):
    _forget_open_indexes(monkeypatch)
    expected = _expected()
    assert expected[0][0]
    _forbid_builds(monkeypatch)
    assert _expected() == expected


def test_a_damaged_kept_index_is_built_again(cache, monkeypatch):
    _forget_open_indexes(monkeypatch)
    expected = _expected()
    _forget_open_indexes(monkeypatch)
    for file in cache.iterdir():
        file.write_bytes(file.read_bytes()[:40])
    assert _expected() == expected


def test_an_index_that_came_with_a_pack_is_read(pack, cache, monkeypatch):
    expected = _expected()
    shutil.rmtree(cache, ignore_errors=True)
    _forbid_builds(monkeypatch)
    with Resolver.from_datapacks(datapack_paths=[pack], warm=False) as resolver:
        assert _answers(resolver) == expected


def test_a_bundle_keeps_the_index_of_a_pack(pack, tmp_path, monkeypatch):
    with Resolver.from_datapacks(datapack_paths=[pack], warm=False) as resolver:
        expected = _answers(resolver)
        with resolver.snapshot() as snapshot:
            bundle = snapshot.export(tmp_path / "bundle")
    _forbid_builds(monkeypatch)
    with Resolver.from_bundle(bundle) as replay:
        # A bundle can be moved away once it is open.
        shutil.rmtree(bundle)
        assert _answers(replay) == expected


def test_an_index_of_other_data_is_not_used(pack):
    """The database changed and the index did not, such as in a pack edited by hand."""
    expected = _expected()
    names = pack / NAMES_FILE
    with closing(SQLiteEntityStore(pack / "entities.sqlite")) as store:
        name_index.build_index(store, ["country/KEN"]).save(names, source="0" * 64)
    metadata = json.loads((pack / "metadata.json").read_text())
    metadata["checksums"]["names"] = sha256_file(names)
    (pack / "metadata.json").write_text(json.dumps(metadata))
    with Resolver.from_datapacks(datapack_paths=[pack], warm=False) as resolver:
        assert _answers(resolver) == expected
