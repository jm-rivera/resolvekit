"""BYOD intake and build: mapped name columns and repeated explicit-ID mints."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from resolvekit._core.api.resolver import Resolver
from resolvekit._core.byod.intake import RecordSchema
from resolvekit._core.byod.result import AugmentResult
from resolvekit._core.errors import RecordsError

from .test_byod_integration import _write_geo_base


@pytest.mark.parametrize("link_on", [None, ["name"], ["iso3"]])
def test_missing_mapped_name_column_raises(link_on: list[str] | None) -> None:
    rows = [{"country": "France", "iso3": "FRA"}]
    with pytest.raises(ValueError, match="'cuontry' not found"):
        RecordSchema.resolve(
            rows, name="name", columns={"name": "cuontry"}, link_on=link_on
        )


def test_augment_missing_mapped_name_column_raises(tmp_path: Path) -> None:
    r0 = Resolver.from_datapacks(datapack_paths=[_write_geo_base(tmp_path)])
    with pytest.raises(ValueError, match="'cuontry' not found"):
        r0.augment(
            [{"country": "France"}], link_on=["name"], columns={"name": "cuontry"}
        )


def _mint_repeated(tmp_path: Path, rows: list[dict[str, str]]) -> AugmentResult:
    r0 = Resolver.from_datapacks(datapack_paths=[_write_geo_base(tmp_path)])
    return r0.augment(
        rows,
        link_on=["iso3"],
        columns={"id": "sid"},
        add_attrs="rest",
        on_miss="mint",
        namespace="custom",
        return_report=True,
        cache=False,
    )


def _attrs(report: AugmentResult, entity_id: str) -> dict[str, object]:
    record = report.resolver.entity(entity_id)
    assert record is not None
    return dict(record.attributes)


def test_repeated_explicit_id_mints_merge_attrs(tmp_path: Path) -> None:
    report = _mint_repeated(
        tmp_path,
        [
            {"sid": "x", "iso3": "ZZZ", "name": "Widget", "price": "3"},
            {"sid": "x", "iso3": "ZZZ", "name": "Widget", "colour": "red"},
        ],
    )
    assert _attrs(report, "custom/x") == {"price": "3", "colour": "red"}


@pytest.mark.parametrize("second", [{"price": "5"}, {"iso3": "ZZY"}, {"size": True}])
def test_repeated_explicit_id_mints_refuse_two_values(
    tmp_path: Path, second: dict[str, object]
) -> None:
    row = {"sid": "x", "iso3": "ZZZ", "name": "Widget", "price": "3", "size": 1}
    with pytest.raises(RecordsError) as caught:
        _mint_repeated(tmp_path, [row, {**row, "price": ""}, row | second])
    [problem] = caught.value.problems
    assert (problem.row, problem.code, problem.same_as) == (2, "repeated_id", 0)


def test_alias_only_mint_takes_first_non_empty_alias(tmp_path: Path) -> None:
    r0 = Resolver.from_datapacks(datapack_paths=[_write_geo_base(tmp_path)])
    report = r0.augment(
        [{"iso3": "ZZZ", "short": "", "long": "Zedonia Republic", "alt": "Zed"}],
        link_on=["iso3"],
        add_aliases=["short", "long", "alt"],
        on_miss="mint",
        namespace="custom",
        return_report=True,
        cache=False,
    )
    assert report.minted == 1
    entity_id = report.resolver.resolve_id("Zedonia Republic")
    assert entity_id is not None
    record = report.resolver.entity(entity_id)
    assert record is not None
    assert record.canonical_name == "Zedonia Republic"


def _stored_attrs(value: object) -> dict[str, object]:
    with Resolver.from_records(
        [{"name": "Lunar", "a": value}],
        name="name",
        attrs=["a"],
        cache=False,
        warm=False,
    ) as resolver:
        record = resolver.entity("Lunar")
        assert record is not None
        return record.attributes


@pytest.mark.parametrize(
    ("value", "stored"), [(Decimal("1.5"), 1.5), (Decimal(3), 3.0)]
)
def test_decimal_attributes_are_stored_as_floats(value: Decimal, stored: float) -> None:
    result = _stored_attrs(value)["a"]
    assert result == stored
    assert type(result) is float


@pytest.mark.parametrize("value", [Decimal("NaN"), Decimal("sNaN")])
def test_decimal_nan_attribute_is_missing(value: Decimal) -> None:
    assert _stored_attrs(value) == {}


@pytest.mark.parametrize("value", [Decimal("Infinity"), [1], {"a": 1}])
def test_unsupported_attribute_names_its_type(value: object) -> None:
    with pytest.raises(ValueError, match=f"finite scalar.*{type(value).__name__}"):
        _stored_attrs(value)


def test_numpy_bool_attributes_are_stored_as_bool() -> None:
    np = pytest.importorskip("numpy")
    assert _stored_attrs(np.bool_(True))["a"] is True
    assert _stored_attrs(np.bool_(False))["a"] is False


@pytest.mark.parametrize(
    ("text", "unit", "stored"),
    [
        ("2020-01-01", "D", "2020-01-01"),
        ("2020-01-01T12:30", "s", "2020-01-01T12:30:00"),
        ("2020-01-01T12:30", "ns", "2020-01-01T12:30:00"),
        ("2020-01-01T00:00:00.000000001", "ns", "2020-01-01T00:00:00.000000001"),
    ],
)
def test_numpy_datetimes_are_stored_as_iso_text(
    text: str, unit: str, stored: str
) -> None:
    np = pytest.importorskip("numpy")
    assert _stored_attrs(np.datetime64(text, unit)) == {"a": stored}


def test_numpy_nat_attribute_is_missing() -> None:
    np = pytest.importorskip("numpy")
    assert _stored_attrs(np.datetime64("NaT", "ns")) == {}
