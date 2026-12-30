"""How each column role converts a cell, and the cache identity that depends on it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import fields
from datetime import date
from decimal import Decimal
from enum import IntEnum
from ipaddress import ip_network
from typing import Any
from uuid import UUID

import pytest

from resolvekit._core.byod.cache import byod_build_identity
from resolvekit._core.byod.intake import (
    ByodRecord,
    RecordSchema,
    missing_declared_ids,
    normalize_records,
)
from resolvekit._core.errors import RecordsError


class _Level(IntEnum):
    HIGH = 3


class _Text(str):
    def __str__(self) -> str:
        return f"<{super().__str__()}>"


class _Labelled:
    def __str__(self) -> str:
        return "label"


_ABSENT = object()

_ROLES: dict[str, Callable[[ByodRecord], Any]] = {
    "id": lambda record: record.entity_id_seed,
    "name": lambda record: record.canonical_name,
    "alias": lambda record: record.aliases,
    "code": lambda record: record.codes,
    "lookup": lambda record: record.lookup_codes,
    "attr": lambda record: record.attrs,
    "type": lambda record: record.entity_type,
}


def _schema(**overrides: Any) -> RecordSchema:
    roles: dict[str, Any] = {
        "id": "id",
        "names": ["name"],
        "aliases": ["alias"],
        "codes": {"code": "code"},
        "attrs": ["attr"],
        "entity_type": "type",
        "entity_type_is_literal": False,
        "lookup_codes": {"lookup": "lookup"},
    }
    return RecordSchema(**roles | overrides)


def _by_role(value: object) -> dict[str, Any]:
    """Put *value* in every column and read back what each role stored."""
    record = _schema().row_to_record(dict.fromkeys(_ROLES, value))
    stored: dict[str, Any] = {}
    for role, read in _ROLES.items():
        found = read(record)
        if isinstance(found, dict):
            found = found.get(role, _ABSENT)
        elif role == "alias":
            found = found[0] if found else _ABSENT
        stored[role] = _ABSENT if found is None else found
    return stored


def _expected(text: str, *, code: str, lookup: object, attr: object) -> dict[str, Any]:
    return dict.fromkeys(("id", "name", "alias", "type"), text) | {
        "code": code,
        "lookup": lookup,
        "attr": attr,
    }


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        # An ID with a space after it is the same ID.
        (" a ", _expected(" a ", code=" a ", lookup=" a ", attr=" a ") | {"id": "a"}),
        (1.0, _expected("1", code="1", lookup="1", attr=1.0)),
        (1.5, _expected("1.5", code="1.5", lookup="1.5", attr=1.5)),
        (7, _expected("7", code="7", lookup="7", attr=7)),
        (True, _expected("True", code="True", lookup=False, attr=True)),
        (_Level.HIGH, _expected("3", code="3", lookup="3", attr=3)),
        (_Text("x"), _expected("<x>", code="<x>", lookup="x", attr="x")),
    ],
)
def test_each_role_converts_a_cell_its_own_way(
    value: object, expected: dict[str, Any]
) -> None:
    stored = _by_role(value)
    assert stored == expected
    assert type(stored["attr"]) is type(expected["attr"]) or isinstance(value, str)


@pytest.mark.parametrize(
    "value", [None, "", " \t", float("nan"), Decimal("NaN"), _Text(" ")]
)
def test_empty_cells_are_absent_in_every_role(value: object) -> None:
    assert _by_role(value) == dict.fromkeys(_ROLES, _ABSENT)


def test_numpy_scalars_become_plain_values() -> None:
    np = pytest.importorskip("numpy")
    text = _by_role(np.str_("x"))
    assert text == _expected("x", code="x", lookup="x", attr="x")
    assert type(text["name"]) is str
    number = _by_role(np.float64(2.0))
    assert number == _expected("2", code="2", lookup="2", attr=2.0)
    assert type(number["attr"]) is float
    assert _by_role(np.float64("nan")) == dict.fromkeys(_ROLES, _ABSENT)


def test_list_cells_supply_aliases_and_a_shared_name_column() -> None:
    row = {"alias": [None, " ", "first", 2.0]}
    shared = _schema(names=["name", "alias"]).row_to_record(row)
    assert shared.canonical_name == "first"
    assert shared.aliases == ["first", "2"]


@pytest.mark.parametrize("column", ["id", "name", "alias", "code", "type"])
@pytest.mark.parametrize(
    "value",
    [
        ["a", "b"],
        {"en": "a"},
        {"a"},
        b"a",
        object(),
        float("inf"),
        Decimal("-Infinity"),
    ],
)
def test_a_cell_without_a_text_form_is_reported(column: str, value: object) -> None:
    if column == "alias" and isinstance(value, list):
        value = [value]  # An alias cell can hold a list of texts.
    with pytest.raises(RecordsError) as caught:
        normalize_records([{"name": "A"} | {column: value}], _schema(), all_new=True)
    assert [(p.row, p.column, p.code) for p in caught.value.problems] == [
        (0, column, "invalid_value")
    ]


@pytest.mark.parametrize(
    "value",
    [date(2020, 1, 31), UUID(int=5), ip_network("10.0.0.0/8"), _Labelled()],
)
def test_an_object_with_a_text_of_its_own_is_stored_as_text(value: object) -> None:
    row = dict.fromkeys(["id", "name", "alias", "code", "type"], value)
    record = _schema().row_to_record(row)
    assert record.entity_id_seed == record.canonical_name == str(value)
    assert record.aliases == [str(value)]
    assert record.entity_type == record.codes["code"] == str(value)


def test_a_numpy_duration_is_stored_as_text_and_an_array_is_refused() -> None:
    np = pytest.importorskip("numpy")
    record = _schema().row_to_record({"name": np.timedelta64(3, "D")})
    assert record.canonical_name == "3 days"
    with pytest.raises(ValueError):
        _schema().row_to_record({"name": "A", "code": np.array(["a", "b"])})


def test_a_column_with_two_roles_is_reported_once() -> None:
    rows = [{"name": "A", "both": ["x", "y"]}, {"name": None, "both": UUID(int=5)}]
    with pytest.raises(RecordsError) as caught:
        normalize_records(rows, _schema(aliases=["both"], attrs=["both"]), all_new=True)
    assert [(p.row, p.column, p.code) for p in caught.value.problems] == [
        (0, "both", "invalid_value"),
        (1, "both", "invalid_value"),
        (1, "name", "empty_name"),
    ]


def test_rest_attributes_follow_each_row() -> None:
    schema = _schema(attrs="rest")
    records = normalize_records(
        [{"name": "A", "z": 1, "b": 2}, {"name": "B", "c": 3}, {"name": "C"}], schema
    )
    assert [list(record.attrs.items()) for record in records] == [
        [("b", 2), ("z", 1)],
        [("c", 3)],
        [],
    ]


def test_infinite_attribute_reports_first_bad_row_and_column() -> None:
    rows = [{"a": 1.0, "b": 2.0}, {"b": float("inf"), "a": float("-inf")}]
    with pytest.raises(RecordsError, match="finite scalar") as caught:
        normalize_records(rows, _schema(attrs=["b", "a"]))
    assert [(p.row, p.column) for p in caught.value.problems] == [(1, "a"), (1, "b")]


@pytest.mark.parametrize("lookup_codes", [None, {}])
def test_unset_and_empty_lookup_codes_stay_distinct(
    lookup_codes: dict[str, str] | None,
) -> None:
    record = _schema(lookup_codes=lookup_codes).row_to_record({"name": "A"})
    assert record.lookup_codes == lookup_codes


def test_missing_declared_ids_reports_each_empty_or_absent_id() -> None:
    rows = [{"id": "a"}, {"id": " "}, {"id": 0}, {}]
    problems = missing_declared_ids(rows, "id")
    assert [problem.row for problem in problems] == [1, 3]


def test_record_holds_exactly_the_dataclass_fields() -> None:
    record = _schema().row_to_record({"name": "A"})
    assert list(vars(record)) == [field.name for field in fields(ByodRecord)]


def test_cache_identity_is_stable() -> None:
    """A changed digest orphans every pack that users already have cached.

    Update it only for an intended change, such as a new ``NORMALIZER_VERSION``.
    """
    rows = [
        {"id": "a", "name": " Café ", "alias": ["x", None, 2.0], "attr": 1.5},
        {"id": 2, "name": 1.0, "code": 4.0, "lookup": True, "attr": True},
        {"id": None, "name": "C", "code": "04", "lookup": 4.0, "type": "org"},
    ]
    identity = byod_build_identity(
        records=normalize_records(rows, _schema()),
        domain="custom",
        namespace="ns",
        pack_type="base",
        options={},
    )
    assert (
        identity == "a10691c3b89e67c0efd66b2e6d38822d204fe1dcc366d0062a5da03a12d1d0f2"
    )
