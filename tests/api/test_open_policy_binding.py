"""Regression coverage for binding canonical open options and scoring artifacts."""

import hashlib
import json
import shutil
from pathlib import Path

import pytest

import resolvekit as rk
from resolvekit.calibration.dataset import LabeledExample
from resolvekit.calibration.fitting import fit_scoring_model
from resolvekit.calibration.scoring_model import (
    load_scoring_model,
    save_scoring_model,
)
from resolvekit.capabilities import ConfidenceThreshold, DefaultMatching
from resolvekit.core.config import _reset_config
from resolvekit.core.registry import _pack_factories
from resolvekit.packs.geo import GeoPack
from resolvekit.packs.geo.extractor import GeoFeatureExtractor
from resolvekit.packs.org import OrgPack


def test_configure_captures_output_list():
    choices = ["iso3"]
    try:
        rk.configure(default_to=choices)
        choices[0] = "iso2"
        with pytest.raises(ValueError, match="only strings"):
            rk.configure(default_to=["iso2", 1])
        assert rk.resolve("France") == "FRA"
        rk.reset()
        assert rk.resolve("France") == "FRA"
    finally:
        rk.reset()
        _reset_config()


def test_datapack_factory_captures_output_before_opening_sources(monkeypatch):
    from resolvekit.core.api.loading import module_catalog

    choices = ["iso3"]
    original = module_catalog._ensure_remote_data_available

    def change_choice(*args):
        choices[0] = "iso2"
        return original(*args)

    monkeypatch.setattr(module_catalog, "_ensure_remote_data_available", change_choice)
    with rk.Resolver.from_modules(
        module_ids=["geo.countries"], default_to=choices, warm=False
    ) as resolver:
        assert choices == ["iso2"]
        assert resolver.resolve("France") == "FRA"
        with resolver.variant(capabilities=resolver.capabilities) as peer:
            assert peer.resolve("France") == "FRA"


def test_record_factory_captures_output_before_building_data(monkeypatch):
    from resolvekit.core.byod import prepare

    choices = ["reg"]
    original = prepare.prepare_standalone_pack

    def change_choice(**kwargs):
        choices[0] = "sku"
        return original(**kwargs)

    monkeypatch.setattr(prepare, "prepare_standalone_pack", change_choice)
    with rk.Resolver.from_records(
        [{"name": "Aster Boats", "reg": "R17", "sku": "S29"}],
        name="name",
        codes=["reg", "sku"],
        default_to=choices,
        warm=False,
        cache=False,
    ) as resolver:
        assert choices == ["sku"]
        assert resolver.resolve("Aster Boats") == "R17"


def test_reopening_opaque_catalogue_preserves_its_threshold(monkeypatch):
    class OwnedGeo(GeoPack):
        pass

    monkeypatch.setitem(_pack_factories, "geo", OwnedGeo)
    with rk.Resolver.from_modules(
        module_ids=["geo.countries"],
        capabilities=[ConfidenceThreshold(0.82)],
        warm=False,
    ) as resolver:
        assert resolver.profile.domains["geo"].confidence_threshold == 0.82
        with resolver.variant(capabilities=resolver.capabilities) as peer:
            assert peer.profile.domains["geo"].confidence_threshold == 0.82
            assert (
                peer.resolve("France").to_json() == resolver.resolve("France").to_json()
            )
        with resolver.variant(capabilities=[DefaultMatching()]) as default:
            assert default.profile.domains["geo"].confidence_threshold != 0.82


def test_threshold_updates_the_bound_opaque_policy(monkeypatch):
    from resolvekit.packs.geo.decision import GeoDecisionPolicy

    class FreshPolicyGeo(GeoPack):
        @property
        def decision_policy(self):
            return GeoDecisionPolicy()

    monkeypatch.setitem(_pack_factories, "geo", FreshPolicyGeo)
    with rk.Resolver.from_modules(
        module_ids=["geo.countries"],
        capabilities=[ConfidenceThreshold(1.0)],
        warm=False,
    ) as resolver:
        actual = resolver._runner._runners["geo"]._decision_policy
        assert actual.confidence_threshold == 1.0
        assert resolver.profile.domains["geo"].confidence_threshold == 1.0


def test_threshold_options_roundtrip_through_a_retained_bundle(tmp_path):
    choices = ["iso3", "name"]
    spec = rk.ResolverSpec(
        module_ids=["geo.countries"],
        default_to=["iso3", "name"],
        capabilities=[DefaultMatching(), ConfidenceThreshold(0.0)],
        warm=False,
    )
    spec = rk.ResolverSpec.model_validate_json(spec.model_dump_json())
    with (
        rk.Resolver.from_spec(spec) as from_spec,
        rk.Resolver.from_modules(
            module_ids=["geo.countries"],
            default_to=choices,
            capabilities=[ConfidenceThreshold(0.0)],
            warm=False,
        ) as from_factory,
        from_factory.snapshot() as snapshot,
    ):
        choices[0] = "iso2"
        bundle = tmp_path / "bundle"
        snapshot.export(bundle)
        with (
            snapshot.open() as retained,
            rk.Resolver.from_bundle(bundle) as imported,
            from_factory.variant(capabilities=from_factory.capabilities) as variant,
        ):
            for resolver in (from_spec, from_factory, retained, imported, variant):
                assert resolver.resolve("France") == "FRA"
                assert resolver.fingerprint() == snapshot.id
                assert resolver.profile.domains["geo"].confidence_threshold == 0.0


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
    metadata["artifacts"][role] = name
    metadata["checksums"][role] = hashlib.sha256(data).hexdigest()
    metadata_path.write_text(json.dumps(metadata))
    return target


def _model(**changes):
    return {
        "method": "logistic",
        "feature_names": ["exact_code_hit"],
        "weights": [2.0],
        "bias": 0.2,
        "domain": "geo",
        "schema_version": "geo.features.v1",
        "fit_n_samples": 10,
        **changes,
    }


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
        (_model(domain="org"), "domain"),
        (_model(schema_version="org.features.v1"), "schema"),
        (_model(feature_names=["unregistered"]), "feature"),
        (_model(feature_names=["exact_code_hit"] * 2, weights=[1.0, 1.0]), "duplicate"),
        (_model(weights=[1.0, 2.0]), "weights"),
        (_model(feature_names=[], weights=[]), "feature"),
        (_model(confidence_threshold=1.1), "confidence_threshold"),
        (_model(min_gap=-0.1), "min_gap"),
        (_model(exact_code_min_score=1.1), "exact_code_min_score"),
        (_model(weights=[float("inf")]), "finite"),
    ],
)
def test_rejects_bad_scoring_model_when_opening_datapack(geo_pack, payload, message):
    target = _write_artifact(geo_pack, "model", payload)
    with (
        pytest.raises(ValueError, match=message),
        rk.Resolver.from_datapacks(datapack_paths=[target], warm=False),
    ):
        pass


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
        assert resolver.resolve("France").confidence == pytest.approx(0.91)
        assert resolver.resolve("Germany").confidence == pytest.approx(0.81)

    payload["long_calibrator"] = _isotonic(domain="org")
    _write_artifact(geo_pack, "calibrator", payload)
    with (
        pytest.raises(ValueError, match="domain"),
        rk.Resolver.from_datapacks(datapack_paths=[target], warm=False),
    ):
        pass


def test_fitted_org_model_loads_after_save(tmp_path):
    pytest.importorskip("sklearn")
    examples = [
        LabeledExample(
            query_text="q",
            expected_entity_id="e",
            source_adapter="s",
            domain="org",
            label=label,
            raw_score=0.5,
            features_dict={"exact_code_hit": float(label)},
        )
        for label in (0, 1)
    ]
    path = tmp_path / "model.json"
    save_scoring_model(fit_scoring_model(examples, "org"), path)

    assert load_scoring_model(path).schema_version == "org.features.v1"
    OrgPack(model_path=str(path))


def test_org_model_saved_with_the_geo_schema_still_loads(tmp_path):
    path = tmp_path / "model.json"
    path.write_text(json.dumps(_model(domain="org")))
    OrgPack(model_path=str(path))


def test_reopening_keeps_default_threshold_over_a_factory_override():
    class StricterDefault(rk.Resolver):
        @classmethod
        def from_datapacks(cls, **kwargs):
            kwargs.setdefault("capabilities", [ConfidenceThreshold(0.95)])
            return super().from_datapacks(**kwargs)

    with StricterDefault.from_modules(
        module_ids=["geo.countries"], warm=False
    ) as resolver:
        expected = resolver.profile.domains["geo"].confidence_threshold
        assert expected != 0.95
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
                assert opened.profile.domains["geo"].confidence_threshold == expected


def test_pack_subclass_validates_artifacts_against_its_own_id(tmp_path):
    class Places(GeoPack):
        @property
        def pack_id(self):
            return "places"

    # Artifacts fitted for the built-in geo pack stay usable: the schema is shared.
    for domain in ("places", "geo"):
        calibrator = tmp_path / f"{domain}-calibrator.json"
        calibrator.write_text(json.dumps(_isotonic(domain=domain)))
        model = tmp_path / f"{domain}-model.json"
        model.write_text(json.dumps(_model(domain=domain)))

        Places(calibrator_path=str(calibrator), model_path=str(model))


def test_pack_subclass_with_its_own_schema_keeps_builtin_calibrators(tmp_path):
    class Extractor(GeoFeatureExtractor):
        @property
        def schema_version(self):
            return "places.features.v1"

    class Places(GeoPack):
        pack_id = "places"
        feature_extractor = Extractor()

    calibrator = tmp_path / "calibrator.json"
    calibrator.write_text(json.dumps(_isotonic(domain="geo")))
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
