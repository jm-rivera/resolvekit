"""Every record that cannot be used is reported in one error."""

from __future__ import annotations

import pytest

from resolvekit import Resolver
from resolvekit.errors import RecordsError


def _found(error: RecordsError) -> list[tuple[int, str | None, str]]:
    return [(p.row, p.column, p.code) for p in error.problems]


def test_from_records_reports_every_problem() -> None:
    rows = [
        {"id": 1, "label": "Aster", "size": 1, "tags": "a"},
        {"id": 2, "label": " ", "size": 2, "tags": "b"},
        {"id": 3, "label": "Birch", "size": float("inf"), "tags": ["c"]},
        {"id": "1", "label": "Cedar", "size": 4, "tags": "d"},
        {"id": 3, "label": "", "size": 5, "tags": "e"},
        *({"id": n, "label": ""} for n in range(4, 24)),
    ]
    with pytest.raises(RecordsError) as caught:
        Resolver.from_records(
            rows, name="label", id="id", attrs=["size", "tags", "size"], cache=False
        )
    assert _found(caught.value) == [
        (1, "label", "empty_name"),
        (2, "size", "invalid_value"),
        (2, "tags", "invalid_value"),
        (3, "id", "repeated_id"),
        (4, "label", "empty_name"),
        (4, "id", "repeated_id"),
        *((row, "label", "empty_name") for row in range(5, 25)),
    ]


def test_an_unreadable_id_keeps_its_row() -> None:
    # Python does not turn an integer this long into text.
    rows = [{"id": 10**5000, "label": "Aster"}, {"id": 2, "label": ""}]
    with pytest.raises(RecordsError) as caught:
        Resolver.from_records(rows, name="label", id="id", cache=False)
    assert _found(caught.value) == [
        (0, None, "invalid_value"),
        (1, "label", "empty_name"),
    ]


@pytest.fixture
def base():
    rows = [
        {"id": "a", "label": "Aster", "sku": "S1"},
        {"id": "b", "label": "Birch", "sku": "S2"},
        {"id": "c", "label": "Birch", "sku": "S3"},
    ]
    with Resolver.from_records(
        rows, name="label", id="id", codes=["sku"], cache=False
    ) as resolver:
        yield resolver


def test_augment_reports_every_record_without_one_match(base: Resolver) -> None:
    rows = [{"name": "Aster"}, {"name": "Birch"}, {"name": "Cedar"}, {"name": None}]
    with pytest.raises(RecordsError) as caught:
        base.augment(rows, link_on=["name"], on_miss="error", cache=False)
    assert _found(caught.value) == [
        (1, None, "ambiguous"),
        (2, None, "not_found"),
        (3, None, "invalid_key"),
    ]


def test_augment_reports_every_new_record_with_the_id_of_another(
    base: Resolver,
) -> None:
    rows = [
        {"sku": "S8", "name": "Cedar", "key": "a"},
        {"sku": "S9", "name": "Dogwood", "key": "d"},
        {"sku": "S7", "name": "Elder", "key": "b"},
    ]
    with pytest.raises(RecordsError) as caught:
        base.augment(
            rows, link_on=["sku"], columns={"id": "key"}, on_miss="mint", cache=False
        )
    assert _found(caught.value) == [(0, None, "id_in_use"), (2, None, "id_in_use")]
