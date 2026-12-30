"""Bundle replay needs neither installed manifests nor network discovery."""

from resolvekit import Resolver


def test_bundle_replay_does_not_consult_installed_manifest(tmp_path, monkeypatch):
    with (
        Resolver.from_records(
            [{"name": "Copper Finch"}], name="name", cache=False, warm=False
        ) as original,
        original.snapshot() as snapshot,
    ):
        bundle = snapshot.export(tmp_path / "bundle")
        expected = snapshot.id

    def fail_discovery():
        raise AssertionError("bundle replay must use only verified local metadata")

    monkeypatch.setattr(
        "resolvekit._core.module_registry.get_canonical_manifest_paths", fail_discovery
    )
    with Resolver.from_bundle(bundle) as replay:
        assert replay.fingerprint() == expected
