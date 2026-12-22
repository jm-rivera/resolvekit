"""How each column role converts a cell, and the cache identity that depends on it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import fields
from enum import IntEnum
from typing import Any

import pytest

from resolvekit.core.byod.cache import byod_build_identity
from resolvekit.core.byod.intake import (
    ByodRecord,
    RecordSchema,
    missing_declared_id,
    normalize_records,
)


class _Level(IntEnum):
    HIGH = 3


class _Text(str):
    def __str__(self) -> str:
        return f"<{super().__str__()}>"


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
        (" a ", _expected(" a ", code=" a ", lookup=" a ", attr=" a ")),
        (1.0, _expected("1.0", code="1", lookup="1", attr=1.0)),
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


@pytest.mark.parametrize("value", [None, "", " \t", float("nan"), _Text(" ")])
def test_empty_cells_are_absent_in_every_role(value: object) -> None:
    assert _by_role(value) == dict.fromkeys(_ROLES, _ABSENT)


def test_numpy_scalars_become_plain_values() -> None:
    np = pytest.importorskip("numpy")
    text = _by_role(np.str_("x"))
    assert text == _expected("x", code="x", lookup="x", attr="x")
    assert type(text["name"]) is str
    number = _by_role(np.float64(2.0))
    assert number == _expected("2.0", code="2", lookup="2", attr=2.0)
    assert type(number["attr"]) is float
    assert _by_role(np.float64("nan")) == dict.fromkeys(_ROLES, _ABSENT)


def test_list_cells_supply_aliases_and_a_shared_name_column() -> None:
    row = {"alias": [None, " ", "first", 2.0]}
    shared = _schema(names=["name", "alias"]).row_to_record(row)
    assert shared.canonical_name == "first"
    assert shared.aliases == ["first", "2.0"]
    # A column that holds only names stores a list as one value.
    assert _schema().row_to_record({"name": ["a", "b"]}).canonical_name == "['a', 'b']"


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
    with pytest.raises(ValueError, match=r"^record 1: attribute column 'a' must"):
        normalize_records(rows, _schema(attrs=["b", "a"]))


@pytest.mark.parametrize("lookup_codes", [None, {}])
def test_unset_and_empty_lookup_codes_stay_distinct(
    lookup_codes: dict[str, str] | None,
) -> None:
    record = _schema(lookup_codes=lookup_codes).row_to_record({"name": "A"})
    assert record.lookup_codes == lookup_codes


def test_missing_declared_id_reports_first_empty_or_absent_id() -> None:
    assert missing_declared_id([{"id": "a"}, {"id": 0}], "id") is None
    blank = missing_declared_id([{"id": "a"}, {"id": " "}], "id")
    assert blank == "ID column 'id' is null or blank in row 2"
    absent = missing_declared_id([{"id": "a"}, {}], "id")
    assert absent == "ID column 'id' is missing in row 2"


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
        identity == "e3a695a8a921b055650220146683d71ca31e00bbc84a827782be008153625e82"
    )
