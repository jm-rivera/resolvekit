"""Unit tests for numeric-input coercion helpers and bulk integration.

Covers:
- _numeric_to_str: int / float canonical string conversion
- coerce_lookup_input: scalar and collection-element coercion
- bulk() input containers include list, tuple, dict, pandas, polars, numpy
- resolve() / resolve_id() TypeError surface for bool and unsupported types
"""

from __future__ import annotations

import math
from typing import Any

import pytest

from resolvekit.core.util.lookup_input import _numeric_to_str, coerce_lookup_input

# ---------------------------------------------------------------------------
# _numeric_to_str unit tests
# ---------------------------------------------------------------------------


class TestNumericToStr:
    def test_int_unchanged(self) -> None:
        assert _numeric_to_str(840) == "840"

    def test_zero_int(self) -> None:
        assert _numeric_to_str(0) == "0"

    def test_negative_int(self) -> None:
        assert _numeric_to_str(-1) == "-1"

    def test_integral_float_strips_decimal(self) -> None:
        assert _numeric_to_str(840.0) == "840"

    def test_integral_float_zero(self) -> None:
        assert _numeric_to_str(0.0) == "0"

    def test_non_integral_float_unchanged(self) -> None:
        assert _numeric_to_str(840.5) == "840.5"

    def test_nan_falls_back_to_str(self) -> None:
        # NaN is not equal to its int cast — falls back to str().
        result = _numeric_to_str(float("nan"))
        assert result == "nan"

    def test_inf_falls_back_to_str(self) -> None:
        result = _numeric_to_str(math.inf)
        assert result == "inf"

    def test_large_integral_float(self) -> None:
        assert _numeric_to_str(1_000_000.0) == "1000000"


# ---------------------------------------------------------------------------
# _coerce_item_to_str unit tests
# ---------------------------------------------------------------------------


class TestLookupInputCoercion:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("France", "France"),
            (840, "840"),
            (840.0, "840"),
            (840.5, "840.5"),
            (None, None),
            (float("nan"), None),
        ],
    )
    def test_supported_values(self, value: object, expected: str | None) -> None:
        assert coerce_lookup_input(value) == expected

    @pytest.mark.parametrize("value", [True, False, b"US", []])
    def test_invalid_values_raise(self, value: object) -> None:
        with pytest.raises(TypeError):
            coerce_lookup_input(value)


@pytest.mark.parametrize("kind", ["list", "tuple", "dict", "numpy", "pandas", "polars"])
def test_bulk_numeric_and_null_across_shapes(kind: str) -> None:
    from resolvekit import Resolver

    values: Any = [840.0, None]
    if kind == "tuple":
        values = tuple(values)
    elif kind == "dict":
        values = {"first": 840.0, "second": None}
    elif kind == "numpy":
        np = pytest.importorskip("numpy")
        values = np.array([840.0, float("nan")], dtype=np.float64)
    elif kind == "pandas":
        pd = pytest.importorskip("pandas")
        values = pd.Series(values, dtype="Float64")
    elif kind == "polars":
        pl = pytest.importorskip("polars")
        values = pl.Series(values, dtype=pl.Float64)
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        result = resolver.bulk(values=values, from_system="iso_numeric")
        assert [row.entity_id for row in result.source] == ["country/USA", None]


def test_bulk_accepts_numpy_scalars_in_mixed_and_pandas_object_rows() -> None:
    np = pytest.importorskip("numpy")
    pd = pytest.importorskip("pandas")
    from resolvekit import Resolver

    values = [np.int32(4), np.float32(4), "France"]
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        assert resolver.bulk(values=values, to="iso3") == ["AFG", "AFG", "FRA"]
        series = pd.Series(values, dtype=object)
        assert resolver.bulk(values=series, to="iso3").tolist() == ["AFG", "AFG", "FRA"]


# ---------------------------------------------------------------------------
# resolve() / resolve_id() TypeError surface (no data needed — uses mock)
# ---------------------------------------------------------------------------


class TestResolveTypeErrors:
    """TypeError is raised for bool and other unsupported scalar types."""

    @pytest.fixture
    def resolver(self, geo_test_datapack: Any) -> Any:
        from resolvekit.core.api.resolver import Resolver

        r = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        yield r
        r.close()

    def test_bool_true_raises(self, resolver: Any) -> None:
        with pytest.raises(TypeError, match="bool"):
            resolver.resolve(True)

    def test_bool_false_raises(self, resolver: Any) -> None:
        with pytest.raises(TypeError, match="bool"):
            resolver.resolve(False)

    def test_bytes_raises(self, resolver: Any) -> None:
        with pytest.raises(TypeError):
            resolver.resolve(b"US")

    def test_none_returns_no_match_result(self, resolver: Any) -> None:
        from resolvekit.core.model import ResolutionStatus

        result = resolver.resolve(None, to=None)
        assert result.status == ResolutionStatus.NO_MATCH

    def test_none_resolve_id_returns_none(self, resolver: Any) -> None:
        assert resolver.resolve_id(None) is None

    def test_bool_resolve_id_raises(self, resolver: Any) -> None:
        with pytest.raises(TypeError, match="bool"):
            resolver.resolve_id(True)


def test_integral_values_wider_than_float_keep_their_own_identity():
    from fractions import Fraction

    from resolvekit import Resolver

    high = 2**53 + 1
    exact = Fraction(high, 1)
    assert coerce_lookup_input(exact) == str(high)
    with Resolver.from_records(
        [{"name": "Neighbour", "sku": high - 1}, {"name": "Target", "sku": exact}],
        name="name",
        codes=["sku"],
        cache=False,
        warm=False,
    ) as r:
        assert r.resolve(exact, from_system="sku", to="name") == "Target"
        assert r.bulk(
            values=[high - 1, exact, str(high)], from_system="sku", to="name"
        ) == ["Neighbour", "Target", "Target"]
        assert r.resolve(exact, from_system="sku").explain().query_text == str(high)


def test_numpy_extended_precision_is_not_narrowed():
    np = pytest.importorskip("numpy")
    if np.finfo(np.longdouble).nmant <= 52:
        pytest.skip("longdouble has no additional precision on this platform")
    assert coerce_lookup_input(np.longdouble("9007199254740993")) == "9007199254740993"


def test_extended_float_beyond_integer_digit_limit_keeps_scientific_spelling():
    import sys

    np = pytest.importorskip("numpy")
    limit = sys.get_int_max_str_digits()
    if not limit or limit >= np.finfo(np.longdouble).maxexp * math.log10(2) - 2:
        pytest.skip("extended float range is within the integer digit limit")
    value = np.longdouble(f"1e{limit + 1}")
    assert coerce_lookup_input(value) == str(value)
