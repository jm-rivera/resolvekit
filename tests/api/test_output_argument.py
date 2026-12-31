"""Without ``to=`` a call gives a result, and with it a value.

"European Union" is the example without an iso3 code. It is in
``geo.continental_unions``, which module selection has to name.
"""

from __future__ import annotations

from collections.abc import Iterator
from enum import Enum
from pathlib import Path
from typing import Any

import pytest

import resolvekit as rk
from resolvekit import EntityRecord, OutputMissingError, ResolutionResult, Resolver
from resolvekit._core.errors import UnknownOutputError
from resolvekit._core.model.bulk_result import BulkResult
from resolvekit.errors import ResolvekitWarning

UNKNOWN = "zzz_not_a_place_xyzzy"


@pytest.fixture(scope="module")
def r() -> Resolver:
    return Resolver.from_modules(module_ids=["geo.countries", "geo.continental_unions"])


@pytest.mark.parametrize("omitted", [{}, {"to": None}])
@pytest.mark.parametrize("module_level", [False, True])
def test_resolve_without_an_output_returns_a_result(
    r: Resolver, omitted: dict, module_level: bool
) -> None:
    with rk.override(r):
        resolve = rk.resolve if module_level else r.resolve
        result = resolve("United States", **omitted)
        assert isinstance(result, ResolutionResult)
        assert result.entity_id == "country/USA"
        # Only the module function fills the entity by default.
        assert (result.entity is not None) is module_level
        assert resolve(UNKNOWN, **omitted).status == rk.ResolutionStatus.NO_MATCH
        assert resolve(None, **omitted).status == rk.ResolutionStatus.NO_MATCH


def test_resolve_with_an_output_returns_its_value(r: Resolver) -> None:
    assert r.resolve("United States", to="iso3") == "USA"
    assert r.resolve(840.0, from_system="iso_numeric", to="iso3") == "USA"
    assert isinstance(r.resolve("United States", to=EntityRecord), EntityRecord)
    assert r.resolve(UNKNOWN, to="iso3") is None

    aliases = r.resolve("United States", to="aliases")
    assert isinstance(aliases, list)
    assert aliases and all(isinstance(alias, str) for alias in aliases)
    with rk.override(r):
        assert rk.resolve("United States", to="aliases") == aliases
    # A view returns text.
    view = r.to("aliases")
    assert view.resolve("United States") == str(aliases)


@pytest.mark.parametrize("to", ["iso3", "aliases", ["iso3", "name"], EntityRecord])
def test_a_missing_input_with_an_output_gives_none(r: Resolver, to: Any) -> None:
    with rk.override(r):
        for text in (None, UNKNOWN):
            assert r.resolve(text, to=to) is None
            assert rk.resolve(text, to=to) is None
            if to is not EntityRecord:
                for on_no_value in ("auto", "raise", "null"):
                    assert r.to(to, on_no_value=on_no_value).resolve(text) is None


@pytest.mark.parametrize(
    "call",
    [
        lambda r: r.resolve(UNKNOWN, to=...),
        lambda r: r.bulk(values=[UNKNOWN], to=...),
        lambda r: r.snap(query=UNKNOWN, candidates=["country/USA"], to=...),
        lambda r: r.suggest("Fra", to=...),
        lambda r: r.parse("France", to=...),
        lambda r: r.to(...),
        lambda r: r.to(None),
    ],
    ids=["resolve", "bulk", "snap", "suggest", "parse", "to", "to-none"],
)
def test_an_output_of_another_type_is_refused(r: Resolver, call) -> None:
    with pytest.raises(TypeError, match="must be"):
        call(r)


def test_attributes_keep_their_stored_types() -> None:
    with Resolver.from_records(
        [{"name": "Jasper Laboratory", "quantity": 3.125, "enabled": False}],
        name="name",
        attrs="rest",
        warm=False,
        cache=False,
    ) as resolver:
        assert resolver.resolve("Jasper Laboratory", to="quantity") == 3.125
        assert resolver.resolve("Jasper Laboratory", to="enabled") is False


@pytest.mark.parametrize("attrs", ["rest", ["site", 2020]])
def test_a_number_as_a_column_name_is_read_as_text(attrs: Any) -> None:
    row = {"name": "Jasper Mine", 2020: 3.5, "site": "North"}
    options = {"name": "name", "attrs": attrs, "warm": False, "cache": False}
    with Resolver.from_records([row], **options) as own:
        assert own.resolve("Jasper Mine", to="2020") == 3.5
        assert own.resolve("Jasper Mine", to="site") == "North"
        with own.augment([row], link_on=["name"], add_attrs="rest", cache=False) as new:
            assert new.resolve("Jasper Mine", to="2020") == 3.5
    column = Enum("column", {"SITE": "site"}, type=str)
    with Resolver.from_records([row], **options | {"attrs": [column.SITE]}) as named:
        assert named.resolve("Jasper Mine", to="site") == "North"
    with Resolver.from_records([row | {2020: None}], **options) as empty:
        assert empty.resolve(UNKNOWN, to="2020") is None
    with pytest.raises(ValueError, match="2020"):
        Resolver.from_records([row | {"2020": 4.5}], **options | {"attrs": "rest"})


def test_bulk_returns_results_or_values(r: Resolver) -> None:
    values = ["France", "Germany"]
    assert isinstance(r.bulk(values=values), BulkResult)
    assert isinstance(r.bulk(values=values, to=None), BulkResult)
    assert r.bulk(values=values, to="iso3") == ["FRA", "DEU"]
    with pytest.raises(UnknownOutputError):
        r.bulk(values=values, to="iso33")
    # No output has a similar name, so the message lists them.
    with pytest.raises(UnknownOutputError) as caught:
        r.bulk(values=values, to="zzqxw")
    assert "iso3" in str(caught.value)


def test_snap_returns_the_entity_id_or_a_value(r: Resolver) -> None:
    call = {"query": "United States", "candidates": ["country/USA", "country/GBR"]}
    assert r.snap(**call) == "country/USA"
    assert r.snap(**call, to=None) == "country/USA"
    assert r.snap(**call, to="iso3") == "USA"
    assert r.to("iso3").snap(**call) == "USA"


# Every method that takes to=, on a text that may match nothing.
OUTPUT_CALLS = {
    "resolve": lambda r, text, to: r.resolve(text, to=to),
    "chain": lambda r, text, to: r.resolve(text, to=[to]),
    "view": lambda r, text, to: r.to(to).resolve(text),
    "bulk": lambda r, text, to: r.bulk(values=[text], to=to, on_no_match="null")[0],
    "bulk-result": lambda r, text, to: r.bulk(values=[text], on_no_match="null").to(to)[
        0
    ],
    "snap": lambda r, text, to: r.snap(query=text, candidates=["m/a", "m/b"], to=to),
    "snap-chain": lambda r, text, to: r.snap(
        query=text, candidates=["m/a", "m/b"], to=[to]
    ),
    "parse": lambda r, text, to: [e.output for e in r.parse(text, to=to).entities],
    "suggest": lambda r, text, to: [s.display for s in r.suggest(text, to=to, top_k=1)],
    "related": lambda r, text, to: r.related("m/a", to=to),
    "within": lambda r, text, to: r.within("m/a", to=to),
}


@pytest.fixture(scope="module")
def mines() -> Iterator[Resolver]:
    rows = [
        {"id": "a", "name": "Jasper Mine", "depth": 12, "site": None, "reg": None},
        {"id": "b", "name": "Opal Mine", "depth": None, "site": None, "reg": None},
    ]
    with Resolver.from_records(
        rows,
        name="name",
        id="id",
        codes=["reg"],
        attrs=["depth", "site"],
        domain="m",
        cache=False,
    ) as own:
        yield own


@pytest.mark.parametrize("call", OUTPUT_CALLS.values(), ids=OUTPUT_CALLS)
def test_an_unknown_output_is_refused_whether_or_not_something_matches(
    mines: Resolver, call
) -> None:
    for text in ("Jasper Mine", UNKNOWN, ""):
        with pytest.raises(UnknownOutputError, match="'depth'") as caught:
            call(mines, text, "dept")
        assert {"depth", "site", "reg", "name"} <= set(caught.value.available)


@pytest.mark.parametrize("output", ["depth", "site", "reg"])
@pytest.mark.parametrize("call", OUTPUT_CALLS.values(), ids=OUTPUT_CALLS)
def test_a_declared_column_is_an_output_even_without_values(
    mines: Resolver, call, output: str
) -> None:
    assert not call(mines, UNKNOWN, output)


def test_declared_columns_are_kept_in_saved_data(tmp_path: Path) -> None:
    rows = [{"name": "Jasper Mine", "site": None, "reg": None}]
    options = {"name": "name", "domain": "m", "namespace": tmp_path.name}
    with Resolver.from_records(rows, **options) as bare:
        with pytest.raises(UnknownOutputError):
            bare.resolve(UNKNOWN, to="site")
        added = bare.augment(rows, link_on=["name"], add_attrs=["site"], cache=False)
        with added:
            assert added.resolve(UNKNOWN, to="site") is None
            with added.snapshot() as saved:
                saved.export(tmp_path / "bundle")
    # The second table differs only in a column without values.
    for _ in range(2):
        with Resolver.from_records(rows, attrs=["site"], **options) as cached:
            assert cached.resolve(UNKNOWN, to="site") is None
    with Resolver.from_records(rows, attrs="rest", **options) as rest:
        assert rest.resolve(UNKNOWN, to="site") is None
    with Resolver.from_bundle(tmp_path / "bundle") as opened:
        assert opened.resolve(UNKNOWN, to="site") is None


@pytest.mark.parametrize(
    "row", [{"name": "Jasper Mine"}, {"name": "Jasper Mine", None: ["spare cell"]}]
)
def test_a_listed_attribute_that_the_data_lacks_is_refused(row: dict) -> None:
    with pytest.raises(ValueError, match="sitee"):
        Resolver.from_records([row], name="name", attrs=["sitee"], cache=False)


def test_related_entities_and_members_read_a_code_or_an_attribute() -> None:
    """One member has the name as a code, one as an attribute, and one lacks it."""
    with (
        Resolver.lite() as base,
        base.augment(
            [{"iso3": "FRA", "key": "f"}],
            link_on=["iso3"],
            add_codes=["key"],
            cache=False,
        ) as coded,
        coded.augment(
            [{"iso3": "DEU", "key": 7}],
            link_on=["iso3"],
            add_attrs=["key"],
            cache=False,
        ) as own,
    ):
        g7 = own.group("G7")
        with pytest.warns(ResolvekitWarning, match="5 of the 7"):
            assert sorted(g7.countries(to="key")) == ["7", "f"]
        inside = own.within("Western Europe", entity_type="geo.country", to="key")
        assert {"f", 7, None} == set(inside)
        assert own.related("France", to="key") == [None]


def test_every_lookup_reads_an_attribute(mines: Resolver) -> None:
    found = {
        name: call(mines, "Jasper Mine", "depth")
        for name, call in OUTPUT_CALLS.items()
        if name not in ("related", "within")
    }
    assert found == {
        "resolve": 12,
        "chain": "12",
        "view": "12",
        "bulk": 12,
        "bulk-result": 12,
        "snap": 12,
        "snap-chain": "12",
        "parse": ["12"],
        "suggest": ["12"],
    }


@pytest.mark.parametrize("on_no_value", ["auto", "raise", "null"])
def test_a_view_applies_its_miss_policy_to_one_value(
    r: Resolver, on_no_value: str
) -> None:
    view = r.to("iso3", on_no_value=on_no_value)
    calls = [
        lambda: view.resolve("European Union"),
        lambda: view.snap(query="European Union", candidates=["EuropeanUnion"]),
    ]
    for call in calls:
        if on_no_value == "null":
            assert call() is None
            continue
        with pytest.raises(OutputMissingError) as caught:
            call()
        assert caught.value.entity_id == "EuropeanUnion"
        assert caught.value.requested == "iso3"


def test_a_view_of_a_chain_takes_the_first_value(r: Resolver) -> None:
    view = r.to(["iso3", "name"])
    assert view.resolve("United States") == "USA"
    assert view.resolve("European Union") == "European Union"


def test_a_view_of_a_closed_resolver_raises() -> None:
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        view = resolver.to("iso3")
    with pytest.raises(RuntimeError):
        view.resolve("United States")


@pytest.mark.parametrize("removed", ["default_to", "on_missing"])
@pytest.mark.parametrize(
    "construct",
    [
        lambda **kw: Resolver(None, **kw),
        Resolver.auto,
        Resolver.lite,
        lambda **kw: Resolver.from_modules(module_ids=["geo.countries"], **kw),
        lambda **kw: Resolver.from_datapacks(datapack_paths=["unused"], **kw),
        lambda **kw: Resolver.from_records([{"name": "A"}], name="name", **kw),
        lambda **kw: Resolver.from_spec({"sources": [{"type": "modules"}]}, **kw),
    ],
    ids=["init", "auto", "lite", "modules", "datapacks", "records", "spec"],
)
def test_constructors_refuse_an_output(construct, removed: str) -> None:
    with pytest.raises(TypeError, match=r"Resolver\.to\("):
        construct(**{removed: None})


def test_as_result_is_refused(r: Resolver) -> None:
    for resolve in (r.resolve, rk.resolve):
        with pytest.raises(TypeError, match="to="):
            resolve("France", as_result=True)
    with pytest.raises(TypeError, match=r"resolve\(\)"):
        r.to("iso3").resolve("France", as_result=False)


@pytest.mark.parametrize(
    ("keyword", "system"),
    [
        ("iso3", "iso3"),
        ("alpha_2", "iso2"),
        ("alpha_3", "iso3"),
        ("numeric", "iso_numeric"),
        ("undata:coo", "undata:coo"),
    ],
)
def test_code_keywords_of_entity_are_refused(
    r: Resolver, keyword: str, system: str
) -> None:
    for entity in (r.entity, rk.entity):
        for args in ((), ("France",)):
            with pytest.raises(TypeError, match=f'from_system="{system}"'):
                entity(*args, **{keyword: "FRA"})
