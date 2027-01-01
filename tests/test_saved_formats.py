"""Files saved by earlier and later versions of resolvekit."""

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import ValidationError

from resolvekit import ResolutionContext, Resolver, ResolverSpec
from resolvekit._core.catalogue import bundle
from resolvekit._core.datapack import DataPackMetadata, LoadedDataPack
from resolvekit.capabilities import (
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FuzzyMatching,
    PreferTypes,
)
from resolvekit.errors import BundleError
from resolvekit.evals import (
    Blocked,
    Case,
    Comparison,
    Dataset,
    IncompleteEvidenceError,
    NoMatch,
    Report,
    Resolved,
)
from resolvekit.evals._cli import main
from tests.fixtures.saved.write import INPUTS, Prefixed, index_of_places

FIXTURES = Path(__file__).parent / "fixtures"
SAVED = FIXTURES / "saved"

# A bundle records the resolvekit code, which every change makes different.
pytestmark = pytest.mark.filterwarnings("ignore:The bundle was exported:UserWarning")


def _saved(name: str) -> dict:
    return json.loads((SAVED / name).read_bytes())


def _open_bundle(path: Path) -> Resolver:
    """Open a copy, so that a failed test cannot change the saved file."""
    shutil.copytree(SAVED / "bundle", path)
    return Resolver.from_bundle(path)


def test_saved_recipe_opens():
    recipe = ResolverSpec.model_validate_json((SAVED / "recipe.json").read_bytes())
    assert recipe.capabilities == (
        DefaultMatching(),
        ForDomain("custom", [FuzzyMatching(), ExactMatching()]),
        PreferTypes(["fund", "company"]),
    )
    with Resolver.from_spec(recipe, inputs=INPUTS) as resolver:
        assert resolver.resolve_id("Sunbird") == "custom/17"
        assert resolver.resolve_id("mystery") is None


def test_saved_recipe_with_a_capability_of_your_own_opens():
    saved = (SAVED / "recipe_with_own_capability.json").read_bytes()
    recipe = ResolverSpec.model_validate_json(saved)
    with Resolver.from_spec(recipe, capability_types=[Prefixed]) as resolver:
        [_, scope] = resolver.capabilities
        assert scope == ForDomain("geo", [Prefixed("code ")])
        assert resolver.resolve_id("code KEN") == "country/KEN"


def test_saved_recipe_with_dates_opens():
    saved = (SAVED / "recipe_with_dates.json").read_bytes()
    recipe = ResolverSpec.model_validate_json(saved)
    first = {"key": "17", "name": "Copper Finch", "start": None, "end": "2019-01-01"}
    later = {"key": "18", "name": "Tern Tools", "start": "2019-01-01", "end": None}
    inputs = {"companies": [first], "additions": [later]}
    with Resolver.from_spec(recipe, inputs=inputs) as resolver:
        for day, valid in {"2018-12-31": first, "2019-01-01": later}.items():
            for row in (first, later):
                found = resolver.resolve(row["name"], context={"as_of": day})
                assert found.is_resolved is (row is valid)
    del first["end"]
    with pytest.raises(ValueError, match="missing column 'end'"):
        Resolver.from_spec(recipe, inputs=inputs)


def test_saved_bundle_and_dataset_reproduce_the_saved_report(tmp_path):
    baseline = Report.model_validate_json((SAVED / "report.json").read_bytes())
    baseline.assert_passed()
    checks = Dataset.from_json((SAVED / "dataset.json").read_bytes())
    with _open_bundle(tmp_path / "bundle") as resolver:
        candidate = checks.evaluate(resolver)
    # The comparison also requires equal digests of the cases, labels and options.
    Comparison.from_reports(
        baseline=baseline, candidate=candidate
    ).assert_no_regressions()


def test_report_without_a_later_field_keeps_its_evidence():
    # This report was saved before reports had a version or custom capabilities.
    saved = (FIXTURES / "evals/report_without_capabilities.json").read_bytes()
    Report(**json.loads(saved)).assert_passed()
    report = Report.model_validate_json(saved)
    report.assert_passed()
    again = Report.model_validate_json(report.to_json(full=True))
    again.assert_passed()
    assert again == report
    assert "capabilities" not in report.summary()


def test_changed_report_without_a_later_field_is_refused():
    report = json.loads(
        (FIXTURES / "evals/report_without_capabilities.json").read_bytes()
    )
    report["rows"][0]["reason"] = "edited"
    with pytest.raises(IncompleteEvidenceError, match="evidence is missing"):
        Report.model_validate(report).assert_passed()


def test_bundle_without_a_later_option_opens(tmp_path, monkeypatch):
    class LaterOptions(bundle._BundleOptions):
        later: int = 3

    class LaterManifest(bundle._BundleManifest):
        options: LaterOptions

    monkeypatch.setattr(bundle, "_BundleManifest", LaterManifest)
    with _open_bundle(tmp_path / "bundle") as resolver:
        assert resolver.resolve_id("Sunbird") == "custom/17"


def test_a_later_metadata_field_keeps_the_digest_that_overlays_record():
    class LaterMetadata(DataPackMetadata):
        later: str | None = None

    path = SAVED / "bundle" / "0"
    raw = json.loads((path / "metadata.json").read_bytes())
    current = LoadedDataPack(DataPackMetadata(**raw), path).content
    assert LoadedDataPack(LaterMetadata(**raw), path).content == current
    changed = LoadedDataPack(LaterMetadata(**raw, later="x"), path).content
    assert changed != current


def test_labels_without_a_later_field_stay_comparable():
    @dataclass(frozen=True, kw_only=True)
    class LaterResolved(Resolved):
        later: str | None = None
        others: tuple[str, ...] = field(default_factory=tuple)

    def contract(label):
        cases = [Case("x", expected=label, id="x")]
        return Dataset(cases=cases).contract

    ids = {"pack_id": "custom", "entity_id": "custom/17"}
    current = contract(Resolved(**ids))
    assert contract(LaterResolved(**ids)) == current
    assert contract(LaterResolved(**ids, later="y")) != current
    assert contract(NoMatch()) != contract(Blocked())


def test_case_context_records_only_the_fields_in_use():
    checks = Dataset(
        pack_id="custom",
        cases=[Case("x", expected="y", context=ResolutionContext(country="US"))],
    )
    with Resolver.from_records([{"name": "x"}], name="name", cache=False) as resolver:
        report = checks.evaluate(resolver)
    assert report.rows[0].supplied_context == {"country": "US"}


@pytest.mark.parametrize("version", [2, 0, True, 1.0, "1", None])
@pytest.mark.parametrize(
    ("name", "read"),
    [
        ("recipe.json", ResolverSpec.model_validate_json),
        ("dataset.json", Dataset.from_json),
        ("report.json", Report.model_validate_json),
    ],
)
def test_a_later_format_is_refused_before_its_fields(name, read, version):
    later = _saved(name) | {"version": version, "later": True}
    with pytest.raises(ValidationError) as caught:
        read(json.dumps(later))
    assert [error["type"] for error in caught.value.errors()] == ["unsupported_version"]


def test_a_later_bundle_is_refused_before_its_fields(tmp_path):
    path = tmp_path / "bundle"
    shutil.copytree(SAVED / "bundle", path)
    later = _saved("bundle/manifest.json") | {"version": 3, "later": True}
    (path / "manifest.json").write_text(json.dumps(later), encoding="utf-8")
    with pytest.raises(BundleError, match=r"unsupported bundle version 3; .* reads 2"):
        Resolver.from_bundle(path)


def test_cli_names_the_unsupported_version(tmp_path, capsys):
    path = tmp_path / "report.json"
    path.write_text(json.dumps(_saved("report.json") | {"version": 2}))
    assert main(["check", str(path)]) == 2
    assert "unsupported report version 2" in capsys.readouterr().err


def test_the_index_of_names_has_the_saved_bytes(tmp_path):
    """Packs come with such an index, and it is read only if its format is this one.

    If this fails, raise ``FORMAT`` in ``_core/matching/index.py``, write the files
    again and build the indexes of the packs again.
    """

    def content(path):
        data = path.read_bytes()
        start = 8 + int.from_bytes(data[:8], "little")
        return json.loads(data[8:start])["format"], data[start:-8]

    index_of_places().save(tmp_path / "places.names", source="places")
    assert content(tmp_path / "places.names") == content(SAVED / "places.names")
