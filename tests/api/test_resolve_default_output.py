"""Integration tests for the resolver's default output.

"European Union" is the example without an iso3 code. It is a continental union
and module selection is authoritative, so ``geo.continental_unions`` is named
explicitly.
"""

from __future__ import annotations

import pytest

import resolvekit as rk
from resolvekit import Resolver, _convenience
from resolvekit.core.errors import OutputMissingError
from resolvekit.core.model import EntityRecord, ResolutionResult


@pytest.fixture(scope="module")
def r_geo() -> Resolver:
    """Resolver over geo.countries with no default output."""
    return Resolver.from_modules(module_ids=["geo.countries"])


@pytest.fixture(scope="module")
def r_iso3() -> Resolver:
    return Resolver.from_modules(
        module_ids=["geo.countries", "geo.continental_unions"], default_to="iso3"
    )


@pytest.fixture(scope="module")
def r_null() -> Resolver:
    return Resolver.from_modules(
        module_ids=["geo.countries", "geo.continental_unions"],
        default_to="iso3",
        on_missing="null",
    )


@pytest.fixture(scope="module")
def r_raise() -> Resolver:
    return Resolver.from_modules(
        module_ids=["geo.countries", "geo.continental_unions"],
        default_to="iso3",
        on_missing="raise",
    )


@pytest.fixture(scope="module")
def r_chain() -> Resolver:
    return Resolver.from_modules(
        module_ids=["geo.countries", "geo.continental_unions"],
        default_to=["iso3", "name"],
    )


class TestReturnTypeMatrix:
    def test_no_spec_omitted_returns_result(self, r_geo: Resolver) -> None:
        result = r_geo.resolve("United States")
        assert isinstance(result, ResolutionResult)
        assert result.entity_id == "country/USA"

    def test_spec_omitted_returns_str(self, r_iso3: Resolver) -> None:
        out = r_iso3.resolve("United States")
        assert out == "USA"
        assert isinstance(out, str)

    def test_scalar_projection_types(self, r_geo: Resolver) -> None:
        aliases = r_geo.resolve("United States", to="aliases")
        assert isinstance(aliases, list)
        assert aliases and all(isinstance(alias, str) for alias in aliases)

        view = r_geo.to("aliases")
        assert view.resolve("United States") == str(aliases)
        assert view.resolve(None) is None
        assert view.resolve(None, as_result=True).status == rk.ResolutionStatus.NO_MATCH

        assert r_geo.resolve(None, to="iso3").status == rk.ResolutionStatus.NO_MATCH
        assert r_geo.resolve(840.0, from_system="iso_numeric", to="iso3") == "USA"

    def test_explicit_ellipsis_is_omission(
        self, r_geo: Resolver, r_iso3: Resolver
    ) -> None:
        assert isinstance(r_geo.resolve("United States", to=...), ResolutionResult)
        assert r_iso3.resolve("United States", to=...) == "USA"
        raw = r_iso3.resolve("United States", to=..., as_result=True)
        assert raw.entity is None
        assert r_iso3.resolve(None, to=...).status == rk.ResolutionStatus.NO_MATCH

    def test_facade_keeps_its_defaults(
        self, r_iso3: Resolver, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_convenience, "_get_default", lambda: r_iso3)

        assert rk.resolve("United States", to=...) == "USA"
        assert isinstance(rk.resolve("United States", to="aliases"), list)
        assert rk.resolve(None, to="iso3").status == rk.ResolutionStatus.NO_MATCH
        assert rk.resolve("United States", to=..., as_result=True).entity is not None
        assert r_iso3.resolve("United States", as_result=True).entity is None

    def test_direct_attributes_preserve_non_string_values(self) -> None:
        with Resolver.from_records(
            [{"name": "Jasper Laboratory", "quantity": 3.125, "enabled": False}],
            name="name",
            attrs="rest",
            warm=False,
            cache=False,
        ) as resolver:
            assert resolver.resolve("Jasper Laboratory", to="quantity") == 3.125
            assert resolver.resolve("Jasper Laboratory", to="enabled") is False

    def test_explicit_to_str(self, r_iso3: Resolver) -> None:
        out = r_iso3.resolve("United States", to="iso2")
        assert out == "US"
        assert isinstance(out, str)

    def test_explicit_to_none_returns_result(self, r_iso3: Resolver) -> None:
        result = r_iso3.resolve("United States", to=None)
        assert isinstance(result, ResolutionResult)
        assert result.entity_id == "country/USA"

    def test_as_result_true_returns_result(self, r_iso3: Resolver) -> None:
        result = r_iso3.resolve("United States", as_result=True)
        assert isinstance(result, ResolutionResult)
        assert result.entity_id == "country/USA"

    def test_explicit_to_entity_record(self, r_iso3: Resolver) -> None:
        out = r_iso3.resolve("United States", to=EntityRecord)
        assert isinstance(out, EntityRecord)

    def test_as_result_plus_explicit_to_raises_value_error(
        self, r_iso3: Resolver
    ) -> None:
        with pytest.raises(ValueError, match="pass either to= or as_result"):
            r_iso3.resolve("United States", to="iso2", as_result=True)


class TestSpecNoMatch:
    def test_no_match_returns_none(self, r_iso3: Resolver) -> None:
        out = r_iso3.resolve("zzz_not_a_place_xyzzy")
        assert out is None

    def test_no_spec_no_match_returns_result(self, r_geo: Resolver) -> None:
        result = r_geo.resolve("zzz_not_a_place_xyzzy")
        assert isinstance(result, ResolutionResult)
        assert not result.is_resolved


class TestOnMissingPolicy:
    def test_scalar_miss_raises_output_missing_error(self, r_raise: Resolver) -> None:
        # European Union entity lacks iso3.
        with pytest.raises(OutputMissingError) as exc_info:
            r_raise.resolve("European Union")
        err = exc_info.value
        assert err.entity_id is not None
        assert "iso3" in err.requested

    def test_on_missing_null_returns_none(self, r_null: Resolver) -> None:
        out = r_null.resolve("European Union")
        assert out is None

    def test_on_missing_auto_scalar_raises(self, r_iso3: Resolver) -> None:
        with pytest.raises(OutputMissingError):
            r_iso3.resolve("European Union")


class TestFallbackChain:
    def test_chain_falls_through_to_name(self, r_chain: Resolver) -> None:
        assert r_chain.resolve("United States") == "USA"

    def test_chain_falls_through_for_iso3_less_entity(self, r_chain: Resolver) -> None:
        out = r_chain.resolve("European Union")
        assert isinstance(out, str)
        assert len(out) > 0


class TestResolveIdImmunity:
    def test_resolve_id_ignores_default_to(self, r_iso3: Resolver) -> None:
        entity_id = r_iso3.resolve_id("United States")
        assert entity_id == "country/USA"

    def test_resolve_id_no_spec_baseline(self, r_geo: Resolver) -> None:
        assert r_geo.resolve_id("France") == "country/FRA"


class TestQueryCacheInvariant:
    def test_cache_hits_and_spec_still_pivots(self, r_iso3: Resolver) -> None:
        r_iso3.diagnostics.cache.clear()
        first = r_iso3.resolve("United States")
        second = r_iso3.resolve("United States")
        assert first == "USA"
        assert second == "USA"
        info = r_iso3.diagnostics.cache.info()
        assert info is not None
        assert info.hits >= 1


class TestAutoTwoForwardingSites:
    @pytest.mark.requires_remote_data
    def test_auto_with_domains_and_default_to_builds(self) -> None:
        r = Resolver.auto(domains=["geo"], default_to="iso3")
        out = r.resolve("France")
        assert out == "FRA"

    def test_auto_without_domains_and_default_to_builds(self) -> None:
        r = Resolver.auto(default_to="iso3")
        out = r.resolve("Germany")
        assert out == "DEU"


def test_closed_resolver_raises_runtime_error(r_iso3: Resolver) -> None:
    with Resolver.from_modules(
        module_ids=["geo.countries"], default_to="iso3"
    ) as r_tmp:
        pass
    with pytest.raises(RuntimeError, match="closed"):
        r_tmp.resolve("United States")


class TestSnapDefaultOutput:
    def test_snap_with_default_spec_pivots(self, r_iso3: Resolver) -> None:
        candidates = [
            "country/USA",
            "country/GBR",
            "country/FRA",
        ]
        out = r_iso3.snap(query="United States", candidates=candidates)
        assert out == "USA"

    def test_snap_explicit_to_none_returns_entity_id(self, r_iso3: Resolver) -> None:
        candidates = ["country/USA", "country/GBR"]
        out = r_iso3.snap(query="United States", candidates=candidates, to=None)
        assert out == "country/USA"

    def test_snap_no_spec_returns_entity_id(self, r_geo: Resolver) -> None:
        candidates = ["country/USA", "country/GBR"]
        out = r_geo.snap(query="United States", candidates=candidates)
        assert out == "country/USA"

    def test_snap_miss_raises_output_missing_error(self, r_iso3: Resolver) -> None:
        # European Union resolves but has no iso3 code.
        with pytest.raises(OutputMissingError):
            r_iso3.snap(query="European Union", candidates=["EuropeanUnion"])
