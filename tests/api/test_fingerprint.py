"""Identity describes the verified live catalogue and effective settings."""

import os
import shutil
import sys

import pytest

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
        pytest.raises(FingerprintError, match="normalizer"),
    ):
        resolver.fingerprint()


def test_fingerprint_rejects_overridden_resolver_behavior(monkeypatch):
    class CustomResolver(Resolver):
        def _sentinel_result(self, text):
            return super()._sentinel_result(text)

    records = [{"name": "Copper Finch"}]
    with (
        CustomResolver.from_records(
            records, name="name", cache=False, warm=False
        ) as customized,
        pytest.raises(FingerprintError, match="_sentinel_result"),
    ):
        customized.fingerprint()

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
        pytest.raises(FingerprintError, match="caller-supplied trace sink"),
    ):
        resolver.fingerprint()


@pytest.mark.parametrize(("minor", "same"), [(0, True), (1, False)])
def test_only_a_minor_python_update_changes_the_implementation(
    monkeypatch, minor, same
):
    from types import SimpleNamespace

    from resolvekit.core.catalogue import identity

    before = identity._implementation_identity.__wrapped__()
    updated = (sys.version_info.major, sys.version_info.minor + minor, 99)
    monkeypatch.setattr(identity, "sys", SimpleNamespace(version_info=updated))
    monkeypatch.setattr(
        identity.platform, "python_version", lambda: ".".join(map(str, updated))
    )
    after = identity._implementation_identity.__wrapped__()
    assert (after == before) is same
