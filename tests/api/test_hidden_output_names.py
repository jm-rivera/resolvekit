"""The user's codes and attributes come before the outputs that are worked out.

An output that reads the entity's own names or ISO codes keeps its meaning. A listed
column with such a name is refused.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from resolvekit import EntityRecord, OutputMissingError, Resolver
from resolvekit._core.model.entity_attributes import KNOWN_PIVOTS
from resolvekit.errors import ResolvekitWarning

READABLE = {
    "codes": {"flag", "iso2", "iso3"},
    "attrs": {"flag", "numeric", "continent"},
}


@pytest.mark.parametrize("role", ["codes", "attrs"])
@pytest.mark.parametrize("column", [*sorted(KNOWN_PIVOTS), "name:fr"])
def test_a_built_in_output_name_is_readable_or_refused(role: str, column: str) -> None:
    rows = [{"label": "Aster Marine", column: "stored"}]
    options = {role: [column]}
    if column in READABLE[role]:
        with Resolver.from_records(rows, name="label", cache=False, **options) as own:
            assert own.resolve("Aster Marine", to=column) == "stored"
            assert own.entity("Aster Marine").to(column) == "stored"
        return
    with pytest.raises(ValueError, match=column):
        Resolver.from_records(rows, name="label", cache=False, **options)


@pytest.fixture(scope="module")
def own_flags() -> Iterator[Resolver]:
    """Countries with a flag and a number of the user's own for Kenya alone."""
    rows = [
        {"iso3": "KEN", "flag": "red", "numeric": 7},
        {"iso3": "UGA", "flag": None, "numeric": None},
    ]
    with (
        Resolver.lite() as base,
        base.augment(
            rows, link_on=["iso3"], add_attrs=["flag", "numeric"], cache=False
        ) as own,
    ):
        yield own


@pytest.mark.parametrize("output, value", [("flag", "red"), ("numeric", 7)])
def test_a_column_never_mixes_the_users_values_with_derived_ones(
    own_flags: Resolver, output: str, value: object
) -> None:
    names = ["Kenya", "Uganda", "France"]
    column = own_flags.bulk(values=names, to=output, on_no_value="null")
    assert column == [value, None, None]
    text = str(value)
    chain = own_flags.bulk(values=names, to=[output, "iso3"])
    assert chain == [text, "UGA", "FRA"]
    parsed = own_flags.parse("Kenya and France", to=output).entities
    assert [entity.output for entity in parsed] == [text, None]
    group = own_flags.within("Eastern Africa", entity_type="geo.country", to=output)
    assert [one for one in group if one is not None] == [value]
    with pytest.raises(OutputMissingError):
        own_flags.resolve("France", to=output)
    with pytest.raises(OutputMissingError):
        own_flags.group("G7").members(to=output)


def test_an_empty_column_of_the_user_also_replaces_the_derived_output() -> None:
    with (
        Resolver.lite() as base,
        base.augment(
            [{"iso3": "KEN", "flag": None}],
            link_on=["iso3"],
            add_attrs=["flag"],
            cache=False,
        ) as own,
    ):
        found = own.bulk(values=["Kenya", "France"], to="flag", on_no_value="null")
        assert found == [None, None]


def test_the_entity_still_gives_its_own_flag_and_number(own_flags: Resolver) -> None:
    kenya = own_flags.resolve("Kenya", to=EntityRecord)
    assert (kenya.flag, kenya.numeric) == ("🇰🇪", "404")


def test_an_unlisted_column_with_a_reserved_name_loads_with_one_warning() -> None:
    rows = [
        {
            "label": "Aster Marine",
            "name": "x",
            "aliases": "y",
            "flag": "red",
            "size": 3,
        }
    ]
    with pytest.warns(ResolvekitWarning) as caught:
        own = Resolver.from_records(rows, name="label", attrs="rest", cache=False)
    [warning] = caught
    assert "'aliases'" in str(warning.message)
    assert "'name'" in str(warning.message)
    assert "'flag'" not in str(warning.message)
    with own:
        assert own.resolve("Aster Marine", to="name") == "Aster Marine"
        assert own.resolve("Aster Marine", to="flag") == "red"
        entity = own.entity("Aster Marine")
        assert entity.attributes["aliases"] == "y"


def test_every_refused_column_is_named() -> None:
    rows = [{"label": "Aster Marine", "aliases": "x", "iso2": "y", "numeric": "7"}]
    with pytest.raises(ValueError, match=r"numeric.*aliases.*iso2") as caught:
        Resolver.from_records(
            rows, name="label", codes=["numeric"], attrs=["aliases", "iso2"]
        )
    # Any number under iso_numeric would replace the ISO number of a country.
    assert "'numeric': declare the column as an attribute" in str(caught.value)


def test_an_attribute_with_the_name_of_a_code_from_another_column_is_refused() -> None:
    rows = [{"label": "Aster Marine", "sku": "old", "new_sku": "S1"}]
    options = {"name": "label", "codes": {"sku": "new_sku"}, "cache": False}
    with pytest.raises(ValueError, match="'sku'"):
        Resolver.from_records(rows, attrs=["sku"], **options)
    with pytest.warns(ResolvekitWarning, match="'sku'"):
        own = Resolver.from_records(rows, attrs="rest", **options)
    with own:
        assert own.resolve("Aster Marine", to="sku") == "S1"
        assert own.entity("Aster Marine").attributes == {"sku": "old"}
        # The link column holds the code, and "sku" another value.
        with pytest.raises(ValueError, match="'sku': rename"):
            own.augment(
                [{"sku": "old", "new_sku": "S1"}],
                link_on=["sku", "name"],
                columns={"sku": "new_sku"},
                add_attrs=["sku"],
                cache=False,
            )
    years = {"label": "Aster Marine", 2020: 1, "code": "S1"}
    with pytest.raises(ValueError, match="'2020'"):
        Resolver.from_records(
            [years], **options | {"codes": {"2020": "code"}}, attrs=[2020, "code"]
        )


@pytest.mark.parametrize("option", ["add_codes", "add_attrs"])
def test_augment_refuses_a_hidden_column(option: str) -> None:
    rows = [{"iso3": "KEN", "aliases": "red"}]
    with (
        Resolver.lite() as base,
        pytest.raises(ValueError, match="aliases"),
    ):
        base.augment(rows, link_on=["iso3"], cache=False, **{option: ["aliases"]})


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
