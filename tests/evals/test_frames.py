from decimal import Decimal

import pytest

from resolvekit._core.api.output_spec import UNSET
from resolvekit.evals import Dataset, InvalidInput, NoMatch, Resolved


def ingest(frame):
    return Dataset.from_dataframe(
        frame,
        id="case",
        input="query",
        expected="target",
        status="status",
        pack_column="pack",
        context={"country": "hint"},
        from_system="system",
        tags=["language"],
    )


def test_frame_backends_freeze_eager_labels_in_row_order():
    pd = pytest.importorskip("pandas")
    pl = pytest.importorskip("polars")
    data = {
        "case": ["007", "003", "991"],
        "query": ["007", "empty", None],
        "target": ["company/01", None, None],
        "status": ["resolved", "no_match", "invalid_input"],
        "pack": ["custom", "custom", "custom"],
        "hint": ["US", None, None],
        "system": ["reg", None, None],
        "language": ["en", "en", None],
    }
    system = ["reg", Decimal("NaN"), None]
    pandas_frame = pd.DataFrame(data | {"system": system}, index=[10, 10, 4])
    polars_frame = pl.DataFrame(data)
    pandas_dataset = ingest(pandas_frame)
    polars_dataset = ingest(polars_frame)
    pandas_frame.loc[10, "target"] = "changed"
    assert pandas_dataset.contract == polars_dataset.contract
    assert [case.id for case in pandas_dataset.cases] == ["007", "003", "991"]
    first, second, third = pandas_dataset.cases
    assert first.input == "007"
    assert first.expected == Resolved(pack_id="custom", entity_id="company/01")
    assert first.context == {"country": "US"}
    assert first.from_system == "reg"
    assert first.tags == {"language": "en"}
    assert second.expected == NoMatch()
    assert third.input is None
    assert third.expected == InvalidInput()
    with pytest.raises(TypeError, match=r"collect\(\)"):
        ingest(polars_frame.lazy())


@pytest.mark.parametrize("backend", ["pandas", "polars"])
def test_frame_columns_supply_match_rules(backend):
    frames = pytest.importorskip(backend)
    frame = frames.DataFrame(
        {
            "id": ["a", "b"],
            "query": ["x", "y"],
            "target": ["company/01", "company/01"],
            "tier": ["exact", None],
            "types": [["fund", "company"], None],
        }
    )
    ruled, unruled = Dataset.from_dataframe(
        frame,
        id="id",
        input="query",
        expected="target",
        pack_id="custom",
        min_tier="tier",
        prefer_types="types",
    ).cases
    assert (ruled.min_tier, ruled.prefer_types) == ("exact", ("company", "fund"))
    assert (unruled.min_tier, unruled.prefer_types) == (None, UNSET)


def test_frame_labels_reject_duplicate_keys_and_missing_gold():
    pd = pytest.importorskip("pandas")
    frame = pd.DataFrame(
        {
            "id": ["001", "001"],
            "query": [12, 12],
            "target": ["company/01", "company/01"],
        }
    )
    kwargs = {"id": "id", "input": "query", "expected": "target", "pack_id": "custom"}
    with pytest.raises(ValueError, match="duplicate case IDs"):
        Dataset.from_dataframe(frame, **kwargs)
    frame.loc[1, "id"] = None
    with pytest.raises(ValueError, match="invalid label row 2"):
        Dataset.from_dataframe(frame, **kwargs)
    frame.loc[1, "id"] = "002"
    frame.loc[1, "target"] = None
    with pytest.raises(ValueError, match="full canonical entity ID"):
        Dataset.from_dataframe(frame, **kwargs)
    with pytest.raises(ValueError, match="either pack_id or pack_column"):
        Dataset.from_dataframe(frame, pack_column="pack", **kwargs)


def test_native_exports_include_qualified_collection_evidence():
    from resolvekit.evals import Case, ParseCase, Span, SuggestCase
    from tests.evals.conftest import companies

    pytest.importorskip("pandas")
    pytest.importorskip("polars")
    entity = Resolved(pack_id="custom", entity_id="company/A17")
    checks = Dataset(
        cases=[
            Case("Aster Boats", expected=entity),
            ParseCase(
                "😀 Aster Boats", expected=[Span(start=2, end=13, identity=entity)]
            ),
            SuggestCase("Aster B", expected=[entity], k=1, fuzzy="never"),
        ]
    )
    with companies() as resolver:
        report = checks.evaluate(resolver)
        comparison = checks.compare(baseline=resolver, candidate=resolver)
    report.assert_passed()
    pandas = report.to_pandas().to_dict("records")
    polars = report.to_polars().to_dicts()
    assert pandas[0]["spans"] is None
    assert pandas[1]["spans"] == polars[1]["spans"]
    assert polars[1]["spans"][0]["identity"]["entity_id"] == "company/A17"
    assert polars[1]["expected_spans"][0]["start"] == 2
    assert pandas[2]["suggestions"] == polars[2]["suggestions"]
    assert polars[2]["suggestions"][0]["identity"]["pack_id"] == "custom"
    assert polars[2]["expected_suggestions"][0]["entity_id"] == "company/A17"
    assert polars[2]["required_rank"] == 1
    paired = comparison.to_polars().to_dicts()
    assert (
        paired[1]["baseline_spans"]
        == paired[1]["candidate_spans"]
        == polars[1]["spans"]
    )
    assert (
        paired[2]["baseline_suggestions"]
        == paired[2]["candidate_suggestions"]
        == polars[2]["suggestions"]
    )


@pytest.mark.parametrize("backend", ["pandas", "polars"])
def test_tabular_and_cli_labels_pair_without_context(backend, tmp_path):
    import json

    from resolvekit.evals import Comparison, Report
    from resolvekit.evals._cli import main
    from tests.evals.conftest import companies

    dataframes = pytest.importorskip(backend)
    frame = dataframes.DataFrame(
        {
            "key": ["007"],
            "query": ["Aster Boats"],
            "gold": ["company/A17"],
            "country": [None],
        }
    )
    checks = Dataset.from_dataframe(
        frame,
        id="key",
        input="query",
        expected="gold",
        pack_id="custom",
        context={"country": "country"},
    )
    labels = tmp_path / "labels.json"
    evidence = tmp_path / "report.json"
    bundle = tmp_path / "bundle"
    labels.write_text(
        json.dumps(
            {
                "pack_id": "custom",
                "cases": [
                    {"id": "007", "input": "Aster Boats", "expected": "company/A17"},
                ],
            }
        )
    )
    with companies() as resolver, resolver.snapshot() as snapshot:
        snapshot.export(bundle)
        tabular = checks.evaluate(resolver)
    assert (
        main(["run", str(labels), "--bundle", str(bundle), "--output", str(evidence)])
        == 0
    )
    cli = Report.model_validate_json(evidence.read_text())
    assert cli.rows[0].supplied_context is tabular.rows[0].supplied_context is None
    Comparison.from_reports(baseline=tabular, candidate=cli).assert_no_regressions()
