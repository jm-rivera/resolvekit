"""Without ``to=`` a call gives a result, and with it a value.

"European Union" is the example without an iso3 code. It is in
``geo.continental_unions``, which module selection has to name.
"""

from __future__ import annotations

from typing import Any

import pytest

import resolvekit as rk
from resolvekit import EntityRecord, OutputMissingError, ResolutionResult, Resolver
from resolvekit.core.errors import UnknownCodeSystemError
from resolvekit.core.model.bulk_result import BulkResult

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


def test_bulk_returns_results_or_values(r: Resolver) -> None:
    values = ["France", "Germany"]
    assert isinstance(r.bulk(values=values), BulkResult)
    assert isinstance(r.bulk(values=values, to=None), BulkResult)
    assert r.bulk(values=values, to="iso3") == ["FRA", "DEU"]
    with pytest.raises(UnknownCodeSystemError):
        r.bulk(values=values, to="iso33")


def test_snap_returns_the_entity_id_or_a_value(r: Resolver) -> None:
    call = {"query": "United States", "candidates": ["country/USA", "country/GBR"]}
    assert r.snap(**call) == "country/USA"
    assert r.snap(**call, to=None) == "country/USA"
    assert r.snap(**call, to="iso3") == "USA"
    assert r.to("iso3").snap(**call) == "USA"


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
