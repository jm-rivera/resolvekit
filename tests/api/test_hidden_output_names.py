"""A stored code or attribute can be read with ``to=``, or it is refused."""

from __future__ import annotations

import pytest

from resolvekit import Resolver
from resolvekit.core.model.entity import CodeRecord, EntityRecord
from resolvekit.core.model.entity_attributes import KNOWN_PIVOTS, read_output


def _to_reads_the_stored_value(role: str, column: str) -> bool:
    stored = {
        "codes": {"codes": [CodeRecord(system=column, value="x", value_norm="x")]},
        "attrs": {"attributes": {column: "x"}},
    }[role]
    entity = EntityRecord(
        entity_id="custom/0",
        entity_type="custom",
        canonical_name="Aster Marine",
        canonical_name_norm="aster marine",
        **stored,
    )
    return read_output(entity, column) == "x"


@pytest.mark.parametrize("role", ["codes", "attrs"])
@pytest.mark.parametrize("column", [*sorted(KNOWN_PIVOTS), "name:fr"])
def test_a_built_in_output_name_is_readable_or_refused(role: str, column: str) -> None:
    rows = [{"label": "Aster Marine", column: "stored"}]
    options = {role: [column]}
    if _to_reads_the_stored_value(role, column):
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


def test_an_attribute_may_repeat_a_column_that_an_output_reads() -> None:
    with (
        Resolver.lite() as base,
        base.augment(
            [{"iso3": "KEN"}], link_on=["iso3"], add_attrs=["iso3"], cache=False
        ) as own,
    ):
        assert own.resolve("Kenya", to="iso3") == "KEN"
        # A row can link by its name here, and then its own iso3 would be hidden.
        with pytest.raises(ValueError, match="iso3"):
            base.augment(
                [{"iso3": "KEN"}],
                link_on=["iso3", "name"],
                add_attrs=["iso3"],
                cache=False,
            )
