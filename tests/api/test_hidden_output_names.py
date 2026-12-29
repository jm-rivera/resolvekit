"""A stored code or attribute can be read with ``to=``, or it is refused."""

from __future__ import annotations

import pytest

from resolvekit import Resolver
from resolvekit.core.model.entity_attributes import KNOWN_PIVOTS

_READ_FROM_DATA = {("codes", "iso2"), ("codes", "iso3"), ("attrs", "continent")}


@pytest.mark.parametrize("role", ["codes", "attrs"])
@pytest.mark.parametrize("column", [*sorted(KNOWN_PIVOTS), "name:fr"])
def test_a_built_in_output_name_is_readable_or_refused(role: str, column: str) -> None:
    rows = [{"label": "Aster Marine", column: "stored"}]
    options = {role: [column]}
    if (role, column) in _READ_FROM_DATA:
        with Resolver.from_records(rows, name="label", cache=False, **options) as own:
            assert own.resolve("Aster Marine", to=column) == "stored"
        return
    with pytest.raises(ValueError, match=column):
        Resolver.from_records(rows, name="label", cache=False, **options)


def test_attrs_rest_refuses_a_hidden_column_but_not_the_name_column() -> None:
    rows = [{"name": "Aster Marine", "colour": "red"}]
    with Resolver.from_records(rows, name="name", attrs="rest", cache=False) as own:
        assert own.resolve("Aster Marine", to="colour") == "red"
    with pytest.raises(ValueError, match="flag"):
        Resolver.from_records(
            [{**rows[0], "flag": "red"}], name="name", attrs="rest", cache=False
        )


def test_a_hidden_column_can_be_stored_under_another_system() -> None:
    rows = [{"label": "Aster Marine", "flag": "red"}]
    with Resolver.from_records(
        rows, name="label", codes={"flag_code": "flag"}, cache=False
    ) as own:
        assert own.resolve("Aster Marine", to="flag_code") == "red"


@pytest.mark.parametrize("option", ["add_codes", "add_attrs"])
def test_augment_refuses_a_hidden_column(option: str) -> None:
    rows = [{"iso3": "KEN", "flag": "red"}]
    with (
        Resolver.lite() as base,
        pytest.raises(ValueError, match="flag"),
    ):
        base.augment(rows, link_on=["iso3"], cache=False, **{option: ["flag"]})
