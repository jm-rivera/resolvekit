"""The index of the names of a pack, from a file that came with it or from the cache."""

import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from importlib.resources import files
from pathlib import Path
from weakref import WeakValueDictionary

import pytest

from resolvekit import Resolver
from resolvekit._core.engine import name_index
from resolvekit._core.store import SQLiteEntityStore
from resolvekit.builder.name_files import (
    NAMES_FILE,
    write_name_file,
    write_shipped_indexes,
)
from resolvekit.builder.utils import sha256_file

DATA = Path(str(files("resolvekit"))) / "_data"
COUNTRIES = DATA / "geo" / "countries"
# resolvekit comes with no index for this choice of packs.
CHOSEN = [COUNTRIES, DATA / "geo" / "regions"]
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


def _expected(paths=(COUNTRIES,)):
    with Resolver.from_datapacks(datapack_paths=[*paths], warm=False) as resolver:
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
    expected = _expected(CHOSEN)
    assert expected[0][0]
    _forbid_builds(monkeypatch)
    assert _expected(CHOSEN) == expected


@pytest.mark.parametrize("end", [40, -1])
def test_a_damaged_kept_index_is_built_again(cache, monkeypatch, end):
    _forget_open_indexes(monkeypatch)
    expected = _expected(CHOSEN)
    _forget_open_indexes(monkeypatch)
    for file in cache.iterdir():
        file.write_bytes(file.read_bytes()[:end])
    assert _expected(CHOSEN) == expected


@pytest.mark.parametrize("damage", ["zeros", "one letter", "other header"])
def test_a_kept_index_with_other_content_is_built_again(cache, monkeypatch, damage):
    _forget_open_indexes(monkeypatch)
    expected = _expected(CHOSEN)
    _forget_open_indexes(monkeypatch)
    for file in cache.iterdir():
        data = file.read_bytes()
        start = 8 + int.from_bytes(data[:8], "little")
        if damage == "zeros":  # as after a crash of the machine
            file.write_bytes(data[: start + 4000] + bytes(len(data) - start - 4000))
        elif damage == "one letter":
            file.write_bytes(data.replace(b'"key_to"', b'"key_tp"', 1))
        else:
            file.write_bytes((2).to_bytes(8, "little") + b"[]" + data[start:])
    assert _expected(CHOSEN) == expected


def test_a_cache_that_cannot_be_written_changes_no_answer(cache, monkeypatch):
    _forget_open_indexes(monkeypatch)
    expected = _expected(CHOSEN)
    _forget_open_indexes(monkeypatch)
    shutil.rmtree(cache)
    cache.write_text("")
    assert _expected(CHOSEN) == expected


@pytest.mark.parametrize("kept", [True, False])
def test_the_default_resolver_reads_the_index_of_the_package(monkeypatch, cache, kept):
    """The first start of a process would otherwise take seconds."""
    if not kept:
        cache.parent.write_text("")  # a file where the cache folder belongs
    _forbid_builds(monkeypatch)
    with Resolver.auto() as resolver:
        assert resolver.resolve("Germny").entity_id == "country/DEU"
        assert resolver.resolve("World Bank").entity_id


def test_records_of_the_caller_use_the_countries_of_the_package(monkeypatch):
    _forget_open_indexes(monkeypatch)
    monkeypatch.setattr(name_index, "_bundled_countries", None)
    with Resolver.from_records([{"n": "Acme"}], name="n", warm=False) as resolver:
        assert resolver.resolve("Acme").entity_id


def test_an_index_of_the_package_is_checked_against_the_packs(tmp_path):
    """If the first assertion fails, run scripts.build.build_name_indexes."""
    assert write_shipped_indexes(DATA, check=True) == []
    root = tmp_path / "data"
    shutil.copytree(DATA, root)
    file = root / "names" / "org.names"
    before = file.read_bytes()
    file.write_bytes(before[:-1])
    assert write_shipped_indexes(root, check=True) == [file]
    assert write_shipped_indexes(root) == [file]
    assert file.read_bytes() == before


def test_queries_at_the_same_time_build_one_index(monkeypatch):
    _forget_open_indexes(monkeypatch)
    builds = []
    build = name_index.build_index

    def counted(store, ids):
        builds.append(store)
        return build(store, ids)

    monkeypatch.setattr(name_index, "build_index", counted)
    with (
        Resolver.from_datapacks(datapack_paths=CHOSEN, warm=False) as resolver,
        ThreadPoolExecutor(4) as pool,
    ):
        found = [*pool.map(resolver.resolve, ["France", "Kenya", "Peru", "Chad"])]
    assert all(one.entity_id for one in found)
    assert len(builds) == 1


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
