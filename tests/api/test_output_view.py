"""Tests for OutputView forwarding."""

from __future__ import annotations

import warnings
from pathlib import Path

import pytest

from resolvekit import Crosswalk, OutputMissingError, Resolver
from resolvekit.core.api.output_view import OutputView
from resolvekit.core.model import ResolutionResult
from resolvekit.core.model.bulk_result import BulkResult


@pytest.fixture(scope="module")
def r_geo() -> Resolver:
    """Resolver over geo.countries with no default output."""
    return Resolver.from_modules(module_ids=["geo.countries"])


class TestOutputViewResolve:
    def test_resolve_returns_configured_output(self, r_geo: Resolver) -> None:
        view = r_geo.to("iso3")
        assert view.resolve("United States") == "USA"

    def test_resolve_id_returns_entity_id_not_pivoted(self, r_geo: Resolver) -> None:
        view = r_geo.to("iso3")
        result = view.resolve_id("United States")
        assert result == "country/USA"
        assert result != "USA"  # must NOT be pivoted


class TestOutputViewBulk:
    def test_bulk_returns_iso3_series(self, r_geo: Resolver) -> None:
        view = r_geo.to("iso3")
        result = view.bulk(values=["France", "Germany"])
        values = list(result)
        assert "FRA" in values
        assert "DEU" in values

    def test_bulk_chain_falls_through_for_iso3_less_entity(
        self, r_geo: Resolver
    ) -> None:
        """Chain ["iso3","name"]: an iso3-less entity falls through to its name."""
        view = r_geo.to(["iso3", "name"])
        result = view.bulk(values=["France", "Germany"])
        values = list(result)
        assert "FRA" in values
        assert "DEU" in values


def test_bound_bulk_keeps_miss_precedence_and_warning_caller() -> None:
    with Resolver.from_modules(
        module_ids=["geo.countries", "geo.continental_unions"],
        warm=False,
    ) as resolver:
        strict = resolver.to("iso3", on_missing="raise")
        view = resolver.to("iso3", on_missing="auto")
        values = ["European Union"]
        with pytest.raises(OutputMissingError):
            strict.bulk(values=values)
        with pytest.raises(OutputMissingError):
            view.bulk(values=values, on_missing="raise")

        raw = resolver.bulk(values=values, to=None)
        assert isinstance(raw, BulkResult)
        assert raw.source[0].is_resolved
        assert resolver.bulk(values=values, to="name") == values
        assert resolver.to("name").bulk(values=values) == values
        for bound in (strict, view):
            with pytest.raises(ValueError, match="output="):
                bound.bulk(values=values, output="invalid", on_error="invalid")
            with pytest.warns(UserWarning, match="column wholly empty") as caught:
                assert bound.bulk(values=values, on_missing="auto") == [None]
            assert Path(caught[0].filename) == Path(__file__)
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                assert bound.bulk(values=values, on_missing="null") == [None]


def test_view_bulk_applies_a_crosswalk(r_geo: Resolver) -> None:
    crosswalk = Crosswalk.from_dict({"Frogland": "country/FRA"})
    values = ["Frogland", "Germany"]
    assert r_geo.to("iso3").bulk(values=values, crosswalk=crosswalk) == ["FRA", "DEU"]
    filled = r_geo.to("iso3").bulk(values=["zzznotacountry"], fill_value="?")
    assert filled == ["?"]


def test_unknown_on_missing_is_rejected(r_geo: Resolver) -> None:
    with pytest.raises(ValueError, match="on_missing="):
        r_geo.to("iso3", on_missing="nul")


class TestOutputViewSnap:
    def test_snap_returns_pivoted_value(self, r_geo: Resolver) -> None:
        view = r_geo.to("iso3")
        result = view.snap(query="Spain", candidates=["country/ESP", "country/FRA"])
        assert result == "ESP"


class TestOutputViewChain:
    def test_chain_view_falls_through_for_no_iso3(self, r_geo: Resolver) -> None:
        """r.to(['iso3','name']) falls back to the name when iso3 is absent."""
        view = r_geo.to(["iso3", "name"])
        assert view.resolve("France") == "FRA"


class TestOutputViewCache:
    def test_resolve_twice_hits_cache(self, r_geo: Resolver) -> None:
        view = r_geo.to("iso3")
        r_geo.diagnostics.cache.clear()
        first = view.resolve("France")
        second = view.resolve("France")
        assert first == "FRA"
        assert second == "FRA"
        info = r_geo.diagnostics.cache.info()
        assert info is not None
        assert info.hits >= 1


class TestOutputViewInvariants:
    def test_output_view_is_frozen(self, r_geo: Resolver) -> None:
        view = r_geo.to("iso3")
        with pytest.raises((AttributeError, TypeError)):
            view._spec = None  # type: ignore[misc]

    def test_building_view_does_not_mutate_resolver(self, r_geo: Resolver) -> None:
        r_geo.to("iso3")
        assert isinstance(r_geo.resolve("France"), ResolutionResult)

    def test_output_view_type(self, r_geo: Resolver) -> None:
        view = r_geo.to("iso3")
        assert isinstance(view, OutputView)
