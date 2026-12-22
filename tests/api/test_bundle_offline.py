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
        "resolvekit.core.module_registry.get_canonical_manifest_paths", fail_discovery
    )
    with Resolver.from_bundle(bundle) as replay:
        assert replay.fingerprint() == expected


def test_bundle_preserves_explicit_routing_from_string_option(tmp_path):
    with (
        Resolver.from_records(
            [{"name": "Copper Finch"}],
            name="name",
            routing_mode="explicit",
            cache=False,
            warm=False,
        ) as original,
        original.snapshot() as snapshot,
    ):
        bundle = snapshot.export(tmp_path / "bundle")
        expected = snapshot.id
    with Resolver.from_bundle(bundle) as replay:
        assert replay.fingerprint() == expected
        assert replay.resolve_id("Copper Finch", domain="custom") == "custom/0"
