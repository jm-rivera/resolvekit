import pytest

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
    pandas_frame = pd.DataFrame(data, index=[10, 10, 4])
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
