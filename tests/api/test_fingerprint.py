"""Identity describes the verified live catalogue and effective settings."""

import os
import shutil
import sys
from pathlib import Path

import pytest

import resolvekit
from resolvekit import Resolver, SentinelBlocklist
from resolvekit.errors import FingerprintError


def test_fingerprint_uses_effective_options_and_locators_do_not_matter(tmp_path):
    with Resolver.from_records(
        [{"name": "Copper Finch"}], name="name", cache=False, warm=False
    ) as base:
        original = base._selection.bases[0].load_path
        relocated = tmp_path / "copy"
        shutil.copytree(original, relocated)
        fingerprint = base.fingerprint()
        assert fingerprint == base.fingerprint()
        with Resolver.from_datapacks(
            datapack_paths=[relocated], cache_size=0, warm=False
        ) as copy:
            assert copy.fingerprint() == fingerprint
        with Resolver.from_datapacks(
            datapack_paths=[relocated],
            sentinel_blocklist=SentinelBlocklist(extra={"Copper Finch"}),
            warm=False,
        ) as changed:
            assert changed.fingerprint() != fingerprint


@pytest.mark.skipif(os.name == "nt", reason="Windows locks open database files")
def test_fingerprint_rejects_replaced_catalogue_even_with_matching_timestamps():
    with Resolver.from_records(
        [{"name": "Copper Finch"}], name="name", cache=False, warm=False
    ) as base:
        database = base._selection.bases[0].db_path
        stamp = database.stat()
        replacement = database.with_name("replacement.sqlite")
        shutil.copyfile(database, replacement)
        os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        replacement.replace(database)
        with pytest.raises(FingerprintError, match="changed"):
            base.fingerprint()


def test_fingerprint_rejects_custom_normalizer():
    from resolvekit.core.util.normalization import TextNormalizer

    class CustomNormalizer(TextNormalizer):
        pass

    with (
        Resolver.from_records(
            [{"name": "Copper Finch"}],
            name="name",
            cache=False,
            warm=False,
            normalizer=CustomNormalizer(),
        ) as resolver,
        pytest.raises(FingerprintError, match="normalizer") as raised,
    ):
        resolver.fingerprint()
    assert raised.value.hint


def test_fingerprint_rejects_overridden_resolver_behavior(monkeypatch):
    class CustomResolver(Resolver):
        def _sentinel_result(self, text):
            return super()._sentinel_result(text)

    records = [{"name": "Copper Finch"}]
    with (
        CustomResolver.from_records(
            records, name="name", cache=False, warm=False
        ) as customized,
        pytest.raises(FingerprintError, match="_sentinel_result") as raised,
    ):
        customized.fingerprint()
    assert raised.value.hint

    with Resolver.from_records(
        records, name="name", cache=False, warm=False
    ) as resolver:
        assert resolver.fingerprint()
        with monkeypatch.context() as patch:
            patch.setattr(resolver, "_sentinel_result", lambda _text: None)
            with pytest.raises(FingerprintError, match="_sentinel_result"):
                resolver.fingerprint()


def test_fingerprint_rejects_caller_supplied_trace_sink():
    from resolvekit.core.explain import MemoryTraceSink

    with (
        Resolver.from_records(
            [{"name": "Copper Finch"}],
            name="name",
            trace=MemoryTraceSink(),
            cache=False,
            warm=False,
        ) as resolver,
        pytest.raises(FingerprintError, match="caller-supplied trace sink") as raised,
    ):
        resolver.fingerprint()
    assert raised.value.hint


@pytest.mark.parametrize(("minor", "same"), [(0, True), (1, False)])
def test_only_a_minor_python_update_changes_the_implementation(
    monkeypatch, minor, same
):
    from types import SimpleNamespace

    from resolvekit.core.catalogue import identity

    before = identity._versions.__wrapped__()
    updated = (sys.version_info.major, sys.version_info.minor + minor, 99)
    monkeypatch.setattr(identity, "sys", SimpleNamespace(version_info=updated))
    monkeypatch.setattr(
        identity.platform, "python_version", lambda: ".".join(map(str, updated))
    )
    after = identity._versions.__wrapped__()
    assert (after == before) is same


def _open(domain):
    if domain == "custom":
        return Resolver.from_records(
            [{"name": "Copper Finch"}], name="name", cache=False, warm=False
        )
    module = {"geo": "geo.countries", "org": "org.providers"}[domain]
    return Resolver.from_modules(module_ids=[module], warm=False)


@pytest.mark.parametrize(
    ("domain", "edited", "same"),
    [
        ("geo", "packs/org/pack.py", True),
        ("geo", "packs/org/data/same_as.json", True),
        ("geo", "packs/custom/pack.py", True),
        ("geo", "packs/geo/pack.py", False),
        ("geo", "packs/geo/data/name_redirects.json", False),
        ("geo", "packs/_artifacts.py", False),
        ("geo", "shared/scoring_base.py", False),
        ("geo", "core/engine/runner.py", False),
        ("custom", "packs/org/pack.py", True),
        # parse() reads organization and custom records with the geo policy.
        ("custom", "packs/geo/pack.py", False),
        ("org", "packs/geo/pack.py", False),
    ],
)
def test_fingerprint_covers_only_the_code_a_domain_uses(
    tmp_path, monkeypatch, domain, edited, same
):
    from resolvekit.core.catalogue import identity

    source = tmp_path / "resolvekit"
    shutil.copytree(
        Path(resolvekit.__file__).parent,
        source,
        ignore=shutil.ignore_patterns("_data", "__pycache__"),
    )
    with (source / edited).open("a", encoding="utf-8") as stream:
        stream.write("\n")
    with _open(domain) as resolver:
        before = resolver.fingerprint()
        monkeypatch.setattr(identity, "_SOURCE", source)
        assert (resolver.fingerprint() == before) is same


def test_identity_covers_the_group_catalogue(monkeypatch):
    from resolvekit.core.catalogue.identity import implementation_identity
    from resolvekit.core.groups import catalogue

    before = implementation_identity(["geo"]).code["groups"]
    edited = catalogue._read_catalogue() + b" "
    monkeypatch.setattr(catalogue, "_read_catalogue", lambda: edited)
    catalogue.load_catalogue.cache_clear()
    assert implementation_identity(["geo"]).code["groups"] != before
    monkeypatch.undo()

    # Groups already in use must be the ones on disk.
    catalogue.load_catalogue()
    monkeypatch.setattr(catalogue, "_read_catalogue", lambda: edited)
    with pytest.raises(ValueError, match="changed"):
        implementation_identity(["geo"])


@pytest.mark.parametrize("domain", ["geo", "org", "custom"])
def test_identity_names_every_pack_whose_code_runs(domain):
    from resolvekit.core.catalogue.identity import implementation_identity

    packs = Path(resolvekit.__file__).parent / "packs"
    # Importing a pack runs its module body, so do that before recording calls.
    known = {name: implementation_identity([name]) for name in ("geo", "org", "custom")}
    files = set()

    def record(frame, event, _arg):
        if event == "call":
            files.add(frame.f_code.co_filename)

    text = "Copper Finch and Frnace met the World Health Organisation"
    previous = sys.getprofile()
    sys.setprofile(record)
    try:
        with _open(domain) as resolver:
            for name in ("France", "Frnace", "WHO", "Copper Fnch"):
                resolver.resolve(name, as_result=True)
                resolver.suggest(name)
            resolver.bulk(values=["Germny", "Copper Finch"])
            resolver.parse(text, correct_spelling=True)
    finally:
        sys.setprofile(previous)
    called = {
        Path(file).relative_to(packs).parts[0]
        for file in files
        if Path(file).is_relative_to(packs)
    }
    assert domain in called
    assert called - {"_artifacts.py"} <= known[domain].code.keys()
