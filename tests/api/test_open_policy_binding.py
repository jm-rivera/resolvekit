"""Regression coverage for binding canonical open options and calibrators."""

import hashlib
import json
import shutil
from pathlib import Path

import pytest

import resolvekit as rk
from resolvekit._packs.geo import GeoPack
from resolvekit._packs.org import OrgPack
from resolvekit.capabilities import ExactMatching
from resolvekit.specs import Modules


def test_options_roundtrip_through_a_retained_bundle(tmp_path):
    spec = rk.ResolverSpec(
        sources=[Modules(["geo.countries"])],
        capabilities=[ExactMatching()],
        warm=False,
    )
    spec = rk.ResolverSpec.model_validate_json(spec.model_dump_json())
    with (
        rk.Resolver.from_spec(spec) as from_spec,
        rk.Resolver.from_modules(
            module_ids=["geo.countries"],
            capabilities=[ExactMatching()],
            warm=False,
        ) as from_factory,
        from_factory.snapshot() as snapshot,
    ):
        bundle = tmp_path / "bundle"
        snapshot.export(bundle)
        with (
            snapshot.open() as retained,
            rk.Resolver.from_bundle(bundle) as imported,
            from_factory.variant(capabilities=from_factory.capabilities) as variant,
        ):
            for resolver in (from_spec, from_factory, retained, imported, variant):
                assert resolver.resolve("France").entity_id == "country/FRA"
                assert resolver.fingerprint() == snapshot.id
                assert resolver.capabilities == (ExactMatching(),)


@pytest.fixture
def geo_pack(tmp_path):
    bundled = Path(rk.__file__).parent / "_data" / "geo" / "countries"
    target = tmp_path / "countries"
    shutil.copytree(bundled, target)
    metadata_path = target / "metadata.json"
    metadata = json.loads(metadata_path.read_text())
    metadata["module_dependencies"] = []
    return target, metadata_path, metadata


def _write_artifact(pack, role, payload):
    target, metadata_path, metadata = pack
    name = f"replacement-{role}.json"
    data = json.dumps(payload).encode()
    (target / name).write_bytes(data)
    metadata["artifacts"] = {role: name}
    metadata["checksums"][role] = hashlib.sha256(data).hexdigest()
    metadata_path.write_text(json.dumps(metadata))
    return target


def _isotonic(**changes):
    return {
        "method": "isotonic",
        "xs": [0.0, 1.0],
        "ys": [0.2, 0.9],
        "domain": "geo",
        "fit_n_samples": 10,
        **changes,
    }


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (_isotonic(xs=[], ys=[]), "knots"),
        (_isotonic(ys=[0.1]), "knots"),
        (_isotonic(xs=[1.0, 0.0]), "increasing"),
        (_isotonic(ys=[0.8, 0.2]), "nondecreasing"),
        (_isotonic(ys=[0.0, 2.0]), "probabilities"),
        (_isotonic(domain="org"), "domain"),
        (
            {
                "method": "platt",
                "a": float("nan"),
                "b": 0,
                "domain": "geo",
                "fit_n_samples": 20,
            },
            "finite",
        ),
    ],
)
def test_rejects_bad_calibrator_when_opening_datapack(geo_pack, payload, message):
    target = _write_artifact(geo_pack, "calibrator", payload)
    with (
        pytest.raises(ValueError, match=message),
        rk.Resolver.from_datapacks(datapack_paths=[target], warm=False),
    ):
        pass


def test_stratified_calibrator_uses_validated_domain_for_each_stratum(geo_pack):
    payload = {
        "method": "stratified",
        "domain": "geo",
        "fit_n_samples": 20,
        "short_calibrator": _isotonic(ys=[0.91, 0.91]),
        "long_calibrator": _isotonic(ys=[0.81, 0.81]),
    }
    target = _write_artifact(geo_pack, "calibrator", payload)
    with rk.Resolver.from_datapacks(datapack_paths=[target], warm=False) as resolver:
        assert resolver.resolve("France").score == pytest.approx(0.91)
        assert resolver.resolve("Germany").score == pytest.approx(0.81)

    payload["long_calibrator"] = _isotonic(domain="org")
    _write_artifact(geo_pack, "calibrator", payload)
    with (
        pytest.raises(ValueError, match="domain"),
        rk.Resolver.from_datapacks(datapack_paths=[target], warm=False),
    ):
        pass


@pytest.mark.parametrize("calibrated_first", [True, False])
def test_the_calibrator_of_any_module_serves_the_domain(geo_pack, calibrated_first):
    payload = _isotonic(ys=[0.91, 0.91])
    regions = Path(rk.__file__).parent / "_data" / "geo" / "regions"
    paths = [_write_artifact(geo_pack, "calibrator", payload), regions]
    with rk.Resolver.from_datapacks(
        datapack_paths=paths if calibrated_first else paths[::-1], warm=False
    ) as resolver:
        assert resolver.resolve("France").score == pytest.approx(0.91)


def test_reopening_keeps_default_matching_over_a_factory_override():
    class StricterDefault(rk.Resolver):
        @classmethod
        def from_datapacks(cls, **kwargs):
            kwargs.setdefault("capabilities", [ExactMatching()])
            return super().from_datapacks(**kwargs)

    with StricterDefault.from_modules(
        module_ids=["geo.countries"], warm=False
    ) as resolver:
        expected = resolver.capabilities
        assert expected != (ExactMatching(),)
        with (
            resolver.augment(
                [{"iso3": "FRA", "nick": "Hexagone"}],
                link_on=["iso3"],
                add_aliases="nick",
                cache=False,
            ) as child,
            resolver.snapshot() as snapshot,
            snapshot.open() as retained,
        ):
            for opened in (child, retained):
                assert opened.capabilities == expected


def test_pack_subclass_takes_a_calibrator_of_its_own_id_or_the_base(tmp_path):
    class Places(GeoPack):
        @property
        def pack_id(self):
            return "places"

    for domain in ("places", "geo"):
        calibrator = tmp_path / f"{domain}-calibrator.json"
        calibrator.write_text(json.dumps(_isotonic(domain=domain)))
        Places(calibrator_path=str(calibrator))


@pytest.mark.parametrize("base", [GeoPack, OrgPack])
def test_pack_subclass_may_set_its_id_after_the_base_init(base):
    class Late(base):
        def __init__(self):
            super().__init__()
            self._id = "late"

        @property
        def pack_id(self):
            return self._id

    assert Late().pack_id == "late"
