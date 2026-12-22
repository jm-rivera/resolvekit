"""Verified replay uses explicit application bindings without importing a recipe."""

import shutil

import pytest

from resolvekit import Resolver
from resolvekit.capabilities import DefaultMatching
from resolvekit.errors import BundleError, FingerprintError
from tests.capabilities.test_authoring import RegistrationPrefix, _prefix


def test_verified_bundle_requires_matching_source_binding(tmp_path):
    calls = []

    def factory(parameters):
        prefix = parameters["prefix"]
        calls.append(prefix)
        parameters["prefix"] = "changed by factory"
        return RegistrationPrefix(prefix=prefix)

    configuration = {"prefix": "reg:"}
    binding = _prefix(
        factory, implementation="warehouse-prefix-v1", parameters=configuration
    )
    configuration["prefix"] = "changed by caller"
    with (
        Resolver.from_records(
            [{"id": "a", "name": "Copper Finch", "reg": "007"}],
            id="id",
            name="name",
            codes=["reg"],
            namespace="company",
            capabilities=[DefaultMatching(), binding],
            cache=False,
            warm=False,
        ) as base,
        base.snapshot() as snapshot,
    ):
        assert base.resolve_id("REG:007") == "company/a"
        with base.variant(capabilities=base.capabilities) as live:
            assert live.resolve_id("REG:007") == "company/a"
        exported = snapshot.export(tmp_path / "exported")
        expected = snapshot.id
    relocated = tmp_path / "relocated"
    shutil.move(exported, relocated)
    observed_calls = list(calls)
    with pytest.raises(BundleError, match="Missing trusted binding"):
        Resolver.from_bundle(relocated)
    with pytest.raises(BundleError, match="does not match"):
        Resolver.from_bundle(
            relocated,
            extensions=[_prefix(factory, implementation="warehouse-prefix-v2")],
        )
    assert calls == observed_calls

    with Resolver.from_bundle(relocated, extensions=[binding]) as replay:
        assert replay.fingerprint() == expected
        assert replay.resolve_id("REG:007") == "company/a"
    assert len(calls) == len(observed_calls) + 1
    assert set(calls) == {"reg:"}
    assert binding.parameters == {"prefix": "reg:"}


def test_opaque_source_is_explorable_but_cannot_be_attested():
    with Resolver.from_records(
        [{"id": "a", "name": "Copper Finch", "reg": "007"}],
        id="id",
        name="name",
        codes=["reg"],
        namespace="company",
        capabilities=[DefaultMatching(), _prefix()],
        cache=False,
        warm=False,
    ) as base:
        assert base.resolve_id("REG:007") == "company/a"
        with pytest.raises(FingerprintError, match="opaque source bindings"):
            base.fingerprint()
        with pytest.raises(FingerprintError, match="opaque source bindings"):
            base.snapshot()


def test_named_recipe_binds_source_once_against_completed_catalogue(tmp_path):
    from resolvekit import ResolverSpec
    from resolvekit.specs import Overlay, RecordSource

    instances = []

    def factory():
        instances.append(RegistrationPrefix())
        return instances[-1]

    source = _prefix(factory, implementation="warehouse-prefix-v1")
    spec = ResolverSpec(
        records=RecordSource("companies", name="name", id="key", cache=False),
        overlays=[
            Overlay("registry", link_on=["name"], add_codes=["reg"], cache=False),
            Overlay("warehouse", link_on=["reg"], add_aliases="alias", cache=False),
        ],
        capabilities=[DefaultMatching(), source],
        default_to="reg",
        warm=False,
    )
    inputs = {
        "companies": [{"key": "17", "name": "Copper Finch"}],
        "registry": [{"name": "Copper Finch", "reg": "007"}],
        "warehouse": [{"reg": "007", "alias": "Sunbird"}],
    }
    restored = ResolverSpec.model_validate_json(spec.model_dump_json())
    with Resolver.from_spec(restored, inputs=inputs, extensions=[source]) as resolver:
        assert len(instances) == 1
        assert resolver.resolve("Sunbird") == "007"
        assert resolver.resolve_id("REG:007") == "custom/17"
        with resolver.snapshot() as snapshot:
            path = snapshot.export(tmp_path / "bundle")
            expected = snapshot.id
    assert instances[0].closed

    with Resolver.from_bundle(path, extensions=[source]) as replay:
        assert replay.fingerprint() == expected
        assert replay.resolve("Sunbird") == "007"
        assert replay.resolve_id("REG:007") == "custom/17"
    assert len(instances) == 2
    assert all(item.closed for item in instances)
