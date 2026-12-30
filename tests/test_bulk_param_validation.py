"""Tests for bulk() parameter validation, output building, and result pickling."""

from __future__ import annotations

import pickle
from typing import Any

import pytest

from resolvekit._core.api.bulk import _bulk_dispatch
from resolvekit._core.api.bulk.native import _detect_input_kind
from resolvekit._core.model.bulk_result import BulkResult
from resolvekit._core.model.entity import CodeRecord, EntityRecord
from resolvekit._core.model.result import ReasonCode, ResolutionResult, ResolutionStatus
from tests.bulk_stub import mock_resolver as _mock_resolver


def _make_resolved(
    entity_id: str = "country/FRA", query: str = "France"
) -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.RESOLVED,
        entity_id=entity_id,
        reasons=[ReasonCode.EXACT_NAME_MATCH],
        query_text=query,
    )


def _make_no_match(query: str = "n/a") -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.NO_MATCH,
        reasons=[ReasonCode.NO_CANDIDATES],
        query_text=query,
    )


def _dispatch(
    resolver: Any,
    values: Any,
    *,
    to: Any = None,
    on_error: str = "raise",
    on_ambiguous: str = "null",
    on_no_value: str = "warn",
    on_no_match: str = "warn",
) -> Any:
    return _bulk_dispatch(
        resolver=resolver,
        values=values,
        to=to,
        domain=None,
        context=None,
        from_system=None,
        on_no_match=on_no_match,
        on_error=on_error,
        on_ambiguous=on_ambiguous,
        on_no_value=on_no_value,
    )


def _make_entity(entity_id: str, iso3: str) -> EntityRecord:
    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.country",
        canonical_name="France",
        canonical_name_norm="france",
        codes=[CodeRecord(system="iso3", value=iso3, value_norm=iso3.lower())],
    )


class TestFinding3PolarsNameError:
    def test_polars_bulk_result_no_crash(self) -> None:
        pl = pytest.importorskip("polars")
        resolver = _mock_resolver({"France": _make_resolved()})
        result = _dispatch(resolver, pl.Series(["France", "Spain"]))
        assert isinstance(result, BulkResult)
        assert result.kind == "polars"

    def test_polars_series_stored_as_object_dtype(self) -> None:
        """pl.Object stops polars from introspecting pydantic models."""
        pl = pytest.importorskip("polars")
        resolver = _mock_resolver({"France": _make_resolved()})
        result = _dispatch(resolver, pl.Series(["France"]))
        assert isinstance(result, BulkResult)
        assert result.values.dtype == pl.Object


class TestFinding22PandasNone:
    def test_none_preserved_not_nan(self) -> None:
        pd = pytest.importorskip("pandas")
        from resolvekit import Resolver

        with Resolver.from_modules(module_ids=["geo.countries"]) as resolver:
            series = resolver.bulk(
                values=pd.Series(["France", "n/a"]), to="iso3", on_no_match="null"
            )

        assert isinstance(series, pd.Series)
        assert series.dtype == object
        assert series.iloc[0] == "FRA"
        assert series.iloc[1] is None

    def test_pandas_series_dtype_object_when_no_pivot(self) -> None:
        pd = pytest.importorskip("pandas")
        resolver = _mock_resolver({"France": _make_resolved()})
        result = _dispatch(resolver, pd.Series(["France"]))
        assert isinstance(result, BulkResult)
        assert result.values.dtype == object


class TestFinding24Pickle:
    def test_pickle_round_trip(self) -> None:
        r = _make_resolved()
        unpickled = pickle.loads(pickle.dumps(r))
        assert unpickled.status == ResolutionStatus.RESOLVED
        assert unpickled.entity_id == "country/FRA"

    def test_pickle_with_private_attrs(self) -> None:
        import weakref

        class _Sentinel:
            """Weakref-able sentinel."""

        r = ResolutionResult(
            status=ResolutionStatus.RESOLVED,
            entity_id="country/FRA",
            reasons=[ReasonCode.EXACT_NAME_MATCH],
        )
        sentinel = _Sentinel()
        priv = r.__pydantic_private__
        assert priv is not None
        priv["_explainer"] = weakref.ref(sentinel)

        unpickled = pickle.loads(pickle.dumps(r))
        assert unpickled.entity_id == "country/FRA"
        # Pickling drops the explainer weakref
        unpriv = unpickled.__pydantic_private__
        assert unpriv is not None
        assert unpriv["_explainer"] is None

    def test_explain_on_unpickled_raises_gracefully(self) -> None:
        from resolvekit._core.errors_base import ExplainNotAvailableError

        r = _make_resolved(query="France")
        unpickled = pickle.loads(pickle.dumps(r))
        with pytest.raises(ExplainNotAvailableError):
            unpickled.explain()


class TestFinding30ParamValidation:
    def _base_dispatch(self, **kwargs: Any) -> Any:
        resolver = _mock_resolver({"France": _make_resolved()})
        return _dispatch(resolver, ["France"], **kwargs)

    def test_on_error_invalid_raises(self) -> None:
        with pytest.raises(ValueError, match="on_error="):
            self._base_dispatch(on_error="raise2")

    def test_on_error_did_you_mean(self) -> None:
        with pytest.raises(ValueError, match="did you mean 'raise'"):
            self._base_dispatch(on_error="raise2")

    def test_on_ambiguous_invalid_raises(self) -> None:
        with pytest.raises(ValueError, match="on_ambiguous="):
            self._base_dispatch(on_ambiguous="Null")

    def test_on_ambiguous_did_you_mean(self) -> None:
        with pytest.raises(ValueError, match="did you mean 'null'"):
            self._base_dispatch(on_ambiguous="Null")

    def test_on_no_value_invalid_raises(self) -> None:
        with pytest.raises(ValueError, match="on_no_value="):
            self._base_dispatch(on_no_value="Raise")

    def test_on_no_value_did_you_mean(self) -> None:
        with pytest.raises(ValueError, match="did you mean 'raise'"):
            self._base_dispatch(on_no_value="Raise")

    def test_on_no_match_invalid_raises(self) -> None:
        with pytest.raises(ValueError, match="on_no_match="):
            self._base_dispatch(on_no_match="auto")

    def test_valid_values_do_not_raise(self) -> None:
        resolver = _mock_resolver(
            {
                "France": _make_resolved().model_copy(
                    update={"entity": _make_entity("country/FRA", "FRA")}
                )
            }
        )
        for name, choices in {
            "on_no_match": ("warn", "null", "raise"),
            "on_ambiguous": ("warn", "null", "raise", "best"),
            "on_no_value": ("warn", "null", "raise"),
            "on_error": ("raise", "warn", "null", "keep"),
        }.items():
            for choice in choices:
                options = {name: choice}
                assert _dispatch(resolver, ["France"], to="iso3", **options) == ["FRA"]


class TestFinding34BulkResultRepr:
    def test_repr_starts_with_angle_bracket(self) -> None:
        resolver = _mock_resolver({"France": _make_resolved()})
        result = _dispatch(resolver, ["France"])
        assert isinstance(result, BulkResult)
        r = repr(result)
        assert r.startswith("<BulkResult"), f"Expected angle-bracket repr, got: {r}"
        assert r.endswith(">"), f"Expected repr to end with >, got: {r}"

    def test_repr_contains_counts(self) -> None:
        resolver = _mock_resolver({"France": _make_resolved()})
        result = _dispatch(resolver, ["France"])
        r = repr(result)
        assert "total=1" in r
        assert "resolved=1" in r

    def test_repr_not_eval_able_as_constructor(self) -> None:
        resolver = _mock_resolver({"France": _make_resolved()})
        result = _dispatch(resolver, ["France"])
        r = repr(result)
        assert "BulkResult(" not in r


class TestFinding36TypeErrorMessage:
    def test_message_includes_dict(self) -> None:

        with pytest.raises(TypeError, match="dict"):
            _detect_input_kind(42)

    def test_polars_dataframe_hint(self) -> None:
        pl = pytest.importorskip("polars")
        df = pl.DataFrame({"name": ["France"]})
        with pytest.raises(TypeError, match="col_name"):
            _detect_input_kind(df)

    def test_pandas_dataframe_hint(self) -> None:
        pd = pytest.importorskip("pandas")
        df = pd.DataFrame({"name": ["France"]})
        with pytest.raises(TypeError, match="col_name"):
            _detect_input_kind(df)

    def test_dict_accepted(self) -> None:
        kind, _ = _detect_input_kind({"a": "France"})
        assert kind == "dict"
