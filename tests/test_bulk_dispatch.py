"""Tests for bulk() narwhals dispatch."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from resolvekit._core.api.bulk import _bulk_dispatch
from resolvekit._core.api.bulk.native import _detect_input_kind
from resolvekit._core.model.bulk_result import BulkResult
from resolvekit._core.model.result import ReasonCode, ResolutionResult, ResolutionStatus
from tests.bulk_stub import mock_resolver as _mock_resolver


def _make_result(
    status: ResolutionStatus = ResolutionStatus.RESOLVED,
    entity_id: str | None = "country/USA",
    query_text: str | None = None,
) -> ResolutionResult:
    return ResolutionResult(
        status=status,
        entity_id=entity_id,
        reasons=[ReasonCode.EXACT_NAME_MATCH],
        query_text=query_text,
    )


def _make_entity(entity_id: str = "country/USA", iso3: str = "USA") -> MagicMock:
    from resolvekit._core.model.entity import CodeRecord, EntityRecord

    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.country",
        canonical_name="United States",
        canonical_name_norm="united states",
        codes=[
            CodeRecord(system="iso3", value=iso3, value_norm=iso3.lower()),
            CodeRecord(system="iso2", value="US", value_norm="us"),
        ],
    )


def test_detect_list():
    kind, vals = _detect_input_kind(["a", "b"])
    assert kind == "list"
    assert vals == ["a", "b"]


def test_detect_tuple():
    kind, _vals = _detect_input_kind(("a",))
    assert kind == "tuple"


def test_detect_numpy():
    np = pytest.importorskip("numpy")
    arr = np.array(["a", "b"])
    kind, _vals = _detect_input_kind(arr)
    assert kind == "numpy"


def test_detect_pandas():
    pd = pytest.importorskip("pandas")
    s = pd.Series(["a", "b"])
    kind, _vals = _detect_input_kind(s)
    assert kind == "pandas"


def test_detect_generator_raises():
    with pytest.raises(TypeError, match="materialize first"):
        _detect_input_kind(x for x in ["a"])


def test_detect_unsupported_raises():
    with pytest.raises(TypeError):
        _detect_input_kind(
            frozenset({"a"})
        )  # frozenset has __len__ but is not a supported kind


def test_list_to_none_returns_bulk_result():
    resolver = _mock_resolver({"US": _make_result()})
    result = _bulk_dispatch(
        resolver=resolver,
        values=["US"],
        to=None,
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    assert isinstance(result, BulkResult)
    assert result.kind == "list"


def test_list_scalar_to_returns_list():
    entity = _make_entity()
    result_obj = _make_result()
    result_obj = result_obj.model_copy(update={"entity": entity})
    resolver = _mock_resolver({"United States": result_obj})

    out = _bulk_dispatch(
        resolver=resolver,
        values=["United States"],
        to="iso3",
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    assert isinstance(out, list)
    assert out == ["USA"]


def test_tuple_scalar_to_returns_tuple():
    entity = _make_entity()
    result_obj = _make_result()
    result_obj = result_obj.model_copy(update={"entity": entity})
    resolver = _mock_resolver({"US": result_obj})

    out = _bulk_dispatch(
        resolver=resolver,
        values=("US",),
        to="iso3",
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    assert isinstance(out, tuple)


def test_numpy_scalar_to_returns_ndarray():
    np = pytest.importorskip("numpy")
    entity = _make_entity()
    result_obj = _make_result()
    result_obj = result_obj.model_copy(update={"entity": entity})
    resolver = _mock_resolver({"US": result_obj})

    arr = np.array(["US"])
    out = _bulk_dispatch(
        resolver=resolver,
        values=arr,
        to="iso3",
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    assert isinstance(out, np.ndarray)


def test_pandas_preserves_index_and_name():
    pd = pytest.importorskip("pandas")
    entity = _make_entity()
    result_obj = _make_result()
    result_obj = result_obj.model_copy(update={"entity": entity})
    resolver = _mock_resolver({"United States": result_obj})

    s = pd.Series(["United States"], index=[42], name="country_col")
    out = _bulk_dispatch(
        resolver=resolver,
        values=s,
        to="iso3",
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    assert isinstance(out, pd.Series)
    assert list(out.index) == [42]
    assert out.name == "country_col"
    assert list(out) == ["USA"]


def test_pandas_to_none_returns_bulk_result_with_pandas_kind():
    pd = pytest.importorskip("pandas")
    resolver = _mock_resolver({"US": _make_result()})
    s = pd.Series(["US"], name="col")
    out = _bulk_dispatch(
        resolver=resolver,
        values=s,
        to=None,
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    assert isinstance(out, BulkResult)
    assert out.kind == "pandas"


def test_dedup_calls_resolve_once_per_unique():
    pd = pytest.importorskip("pandas")

    resolver = _mock_resolver(
        {"United States": _make_result(), "Germany": _make_result()}
    )

    s = pd.Series(["United States", "United States", "Germany", "United States"])
    _bulk_dispatch(
        resolver=resolver,
        values=s,
        to=None,
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    assert [
        call.args[0] for call in resolver._resolve_flow.resolve_row.call_args_list
    ] == [
        "United States",
        "Germany",
    ]


def test_none_in_list_passes_through():
    resolver = _mock_resolver({})
    out = _bulk_dispatch(
        resolver=resolver,
        values=[None, "US"],
        to=None,
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    assert isinstance(out, BulkResult)
    assert out.to_list()[0] is None


def test_nan_in_pandas_passes_through():
    pd = pytest.importorskip("pandas")

    resolver = _mock_resolver({})
    s = pd.Series([float("nan"), "US"])
    out = _bulk_dispatch(
        resolver=resolver,
        values=s,
        to=None,
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    vals = out.to_list()
    assert vals[0] is None


def test_not_found_null_returns_none():
    resolver = _mock_resolver({"X": _make_result(ResolutionStatus.NO_MATCH, None)})
    out = _bulk_dispatch(
        resolver=resolver,
        values=["X"],
        to="iso3",
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    assert out == [None]


def test_fill_value_fills_rows_without_a_match():
    resolver = _mock_resolver({"X": _make_result(ResolutionStatus.NO_MATCH, None)})
    out = _bulk_dispatch(
        resolver=resolver,
        values=["X"],
        to="iso3",
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        fill_value="<unknown>",
        on_error="raise",
        on_ambiguous="null",
    )
    assert out == ["<unknown>"]


def test_not_found_raise():
    from resolvekit._core.errors import ResolutionError

    resolver = _mock_resolver({"X": _make_result(ResolutionStatus.NO_MATCH, None)})
    with pytest.raises(ResolutionError):
        _bulk_dispatch(
            resolver=resolver,
            values=["X"],
            to="iso3",
            domain=None,
            context=None,
            from_system=None,
            on_no_match="raise",
            on_error="raise",
            on_ambiguous="null",
        )


@pytest.mark.parametrize(
    "options",
    [
        {"to": "iso3", "on_no_match": "rasie"},
        {"to": None, "fill_value": "?"},
        {"to": None, "on_no_value": "null"},
    ],
)
def test_options_that_cannot_apply_raise_before_any_row(options):
    resolver = _mock_resolver({})
    with pytest.raises(ValueError):
        _bulk_dispatch(
            resolver=resolver,
            values=["X"],
            domain=None,
            context=None,
            from_system=None,
            on_error="raise",
            on_ambiguous="null",
            **options,
        )
    resolver._resolve_flow.resolve_row.assert_not_called()


def test_on_ambiguous_null_returns_none():
    from resolvekit._core.model.result import CandidateSummary

    candidates = [
        CandidateSummary(entity_id="country/USA"),
        CandidateSummary(entity_id="org/EU"),
    ]
    ambig = ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS,
        candidates=candidates,
        reasons=[ReasonCode.AMBIGUOUS_LOW_GAP],
    )
    resolver = _mock_resolver({"EU": ambig})
    out = _bulk_dispatch(
        resolver=resolver,
        values=["EU"],
        to="iso3",
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    assert out == [None]


def test_on_ambiguous_raise():
    from resolvekit._core.errors import AmbiguousResolutionError
    from resolvekit._core.model.result import CandidateSummary

    candidates = [
        CandidateSummary(entity_id="country/USA"),
        CandidateSummary(entity_id="org/EU"),
    ]
    ambig = ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS,
        candidates=candidates,
        reasons=[ReasonCode.AMBIGUOUS_LOW_GAP],
    )
    resolver = _mock_resolver({"European Union": ambig})
    with pytest.raises(AmbiguousResolutionError):
        _bulk_dispatch(
            resolver=resolver,
            values=["European Union"],
            to="iso3",
            domain=None,
            context=None,
            from_system=None,
            on_no_match="null",
            on_error="raise",
            on_ambiguous="raise",
        )


def test_bulk_result_to_list_returns_pivot_values():
    entity = _make_entity()
    result_obj = _make_result()
    result_obj = result_obj.model_copy(update={"entity": entity})
    resolver = _mock_resolver(
        {"US": result_obj, "DE": _make_result(ResolutionStatus.NO_MATCH, None)}
    )

    out = _bulk_dispatch(
        resolver=resolver,
        values=["US", "DE"],
        to=None,
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    assert isinstance(out, BulkResult)
    assert len(out.to_list()) == 2


def test_kept_error_value_is_not_inspected_again(geo_test_datapack):
    from resolvekit import Resolver

    class InvalidInput:
        @property
        def __class__(self):
            raise RuntimeError("cannot inspect input")

    original = InvalidInput()
    with Resolver.from_datapacks(
        datapack_paths=[geo_test_datapack], warm=False
    ) as resolver:
        result = resolver.bulk(values=[original], on_error="keep")
        assert result.to("iso3")[0] is original
        assert resolver.bulk(values=[original], to="iso3", on_error="keep") == [
            original
        ]
    assert result.source[0].status is ResolutionStatus.ERROR
    assert result.values[0] is original
