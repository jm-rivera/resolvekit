"""Exercise verified scores on the ordinary mixed-pack group tiebreak."""

import hashlib
import json
import math
import shutil
from importlib.resources import files
from pathlib import Path

import pytest

from resolvekit import Resolver
from resolvekit.calibration.models import PlattCalibrator, save_calibrator
from resolvekit.core.engine import RoutingMode
from resolvekit.core.model import ReasonCode
from resolvekit.evals import Case, Dataset, Resolved


def test_calibrated_cross_pack_group_winner_retains_score(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache))
    monkeypatch.setenv("RESOLVEKIT_OFFLINE", "1")
    bundled = files("resolvekit") / "_data" / "geo" / "continental_unions"
    geo = tmp_path / "geo"
    shutil.copytree(Path(str(bundled)), geo)
    metadata_path = geo / "metadata.json"
    metadata = json.loads(metadata_path.read_bytes())
    calibrator_path = geo / "test-calibrator.json"
    probability = 0.94
    save_calibrator(
        PlattCalibrator(
            a=0.0,
            b=math.log((1 - probability) / probability),
            domain="geo",
            fit_n_samples=10,
        ),
        calibrator_path,
    )
    metadata.setdefault("artifacts", {})["calibrator"] = calibrator_path.name
    metadata.setdefault("checksums", {})["calibrator"] = hashlib.sha256(
        calibrator_path.read_bytes()
    ).hexdigest()
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

    with Resolver.from_records([{"name": "European Union"}], name="name", warm=False):
        custom = next((cache / "byod").glob("*/metadata.json")).parent
    domains = ["geo", "custom"]
    expected = Resolved(pack_id="geo", entity_id="EuropeanUnion")
    with Resolver.from_datapacks(
        datapack_paths=[geo, custom], routing_mode=RoutingMode.EXPLICIT, warm=False
    ) as mixed:
        result = mixed.resolve("European Union", domain=domains, as_result=True)
        assert result.reasons == (ReasonCode.GROUP_PREFERENCE_TIEBREAK,)
        assert result.entity_id == expected.entity_id
        assert result.confidence == pytest.approx(probability)
        report = Dataset(
            cases=[Case("European Union", domain=domains, expected=expected)]
        ).evaluate(mixed)
    report.assert_passed()
    assert report.rows[0].observed.verified_probability == pytest.approx(probability)
    assert report.calibration.scores == 1
    assert report.calibration.brier_score == pytest.approx((1 - probability) ** 2)
