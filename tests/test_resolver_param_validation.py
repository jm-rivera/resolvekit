"""Tests for argument validation at the resolver entry points."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from resolvekit._core.api.resolver import (
    _on_ambiguous_error,
    _validate_min_score,
)
from resolvekit._core.errors import UnknownDomainError
from resolvekit._core.util.dates import coerce_as_of


class TestOnAmbiguousValidation:
    def test_error_message_lists_valid_options(self) -> None:
        msg = _on_ambiguous_error("Raise")
        assert "'raise'" in msg
        assert "'null'" in msg
        assert "'best'" in msg

    def test_error_message_suggests_close_match(self) -> None:
        assert "did you mean 'raise'" in _on_ambiguous_error("Raise")


class TestCoerceAsOf:
    def test_none_passes_through(self) -> None:
        assert coerce_as_of(None) is None

    def test_date_passes_through(self) -> None:
        d = date(2020, 1, 1)
        assert coerce_as_of(d) is d

    def test_iso_string_coerced(self) -> None:
        assert coerce_as_of("2020-01-01") == date(2020, 1, 1)

    @pytest.mark.parametrize("unit", ["D", "s", "ns"])
    def test_numpy_datetime_coerced(self, unit: str) -> None:
        np = pytest.importorskip("numpy")
        assert coerce_as_of(np.datetime64("2020-01-01", unit)) == date(2020, 1, 1)
        with pytest.raises(ValueError, match="is not a date"):
            coerce_as_of(np.datetime64("NaT", unit))

    @pytest.mark.parametrize("unit", ["Y", "M", "W", "7D"])
    def test_numpy_unit_longer_than_a_day_raises(self, unit: str) -> None:
        np = pytest.importorskip("numpy")
        with pytest.raises(ValueError):
            coerce_as_of(np.datetime64("2020-01-01", unit))

    def test_bad_string_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="not a valid ISO date"):
            coerce_as_of("not-a-date")

    def test_non_string_non_date_raises_type_error(self) -> None:
        with pytest.raises(TypeError, match="as_of must be"):
            coerce_as_of(20200101)  # type: ignore[arg-type]


class TestMinScoreValidation:
    def test_none_ok(self) -> None:
        _validate_min_score(None)

    def test_in_range_float_ok(self) -> None:
        _validate_min_score(0.9)

    def test_string_raises(self) -> None:
        with pytest.raises(ValueError, match=r"min_score='0\.9'"):
            _validate_min_score("0.9")

    def test_bool_raises(self) -> None:
        with pytest.raises(ValueError, match="min_score"):
            _validate_min_score(True)

    def test_out_of_range_raises(self) -> None:
        with pytest.raises(ValueError, match="out of range"):
            _validate_min_score(5.0)


class TestResolveIdOnAmbiguousValidation:
    @pytest.fixture
    def resolver(self, geo_test_datapack: Any) -> Any:
        from resolvekit._core.api.resolver import Resolver

        r = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        yield r
        r.close()

    def test_typo_raises_before_resolution(self, resolver: Any) -> None:
        with pytest.raises(ValueError, match="on_ambiguous='Raise'"):
            resolver.resolve_id("United States", on_ambiguous="Raise")

    def test_valid_values_do_not_raise_validation(self, resolver: Any) -> None:
        # "null" / "best" never raise the validation error.
        assert resolver.resolve_id("United States", on_ambiguous="null") is not None
        assert resolver.resolve_id("United States", on_ambiguous="best") is not None


class TestParseValidation:
    @pytest.fixture
    def resolver(self, geo_test_datapack: Any) -> Any:
        from resolvekit._core.api.resolver import Resolver

        r = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        yield r
        r.close()

    @pytest.mark.parametrize("text", ["United States", ""])
    def test_unknown_or_empty_domain_raises(self, resolver: Any, text: str) -> None:
        view = resolver.to("iso3")
        candidates = ["United States"] if text else []
        values = [text] if text else []
        for call in (
            resolver.resolve,
            resolver.resolve_id,
            resolver.entity,
            lambda _, domain: resolver.names(domain=domain),
            lambda _, domain: resolver.bulk(values=values, domain=domain),
            lambda _, domain: resolver.parse_bulk(values=values, domain=domain),
            view.resolve,
            lambda _, domain: view.bulk(values=values, domain=domain),
            resolver.parse,
            resolver.suggest,
            resolver.diagnostics.search,
            resolver.diagnostics.inspect,
            lambda _, domain: view.snap(
                query="US", candidates=candidates, domain=domain
            ),
        ):
            with pytest.raises(UnknownDomainError):
                call(text, domain="xyz")
            with pytest.raises(ValueError, match="domain must name at least one"):
                call(text, domain=[])

    @pytest.mark.parametrize("prefix", ["Uni", ""])
    def test_suggest_unknown_fuzzy_raises(self, resolver: Any, prefix: str) -> None:
        with pytest.raises(ValueError, match=r"fuzzy='alway'.*'always'"):
            resolver.suggest(prefix, fuzzy="alway")

    def test_parse_bad_min_score_raises_eagerly(self, resolver: Any) -> None:
        # Eager: raises even when no span would resolve.
        with pytest.raises(ValueError, match="min_score"):
            resolver.parse("zzzz qqqq", min_score="0.9")


def _bundled_geo_available() -> bool:
    try:
        from resolvekit import Resolver

        r = Resolver.from_modules(module_ids=["geo.countries"])
        r.close()
        return True
    except Exception:
        return False


_BUNDLED = _bundled_geo_available()
bundled = pytest.mark.skipif(
    not _BUNDLED, reason="bundled geo module data not available"
)


@bundled
class TestAvailableEntityTypes:
    def test_returns_full_dotted_types(self) -> None:
        from resolvekit import Resolver

        r = Resolver.from_modules(module_ids=["geo.countries"])
        try:
            types = r.available_entity_types()
            assert "geo.country" in types
            assert "geo" not in types
        finally:
            r.close()

    def test_lists_only_types_that_a_record_has(self) -> None:
        import resolvekit as rk

        with rk.Resolver.from_modules(module_ids=["org.companies"]) as resolver:
            assert resolver.available_entity_types() == {"org.company"}
            with pytest.warns(UserWarning, match="org.corporation") as caught:
                resolver.resolve("x", context={"entity_types": ["org.corporation"]})
        # The type is in no module, so the warning must not name one to load.
        assert "org.companies" not in str(caught[0].message)

    def test_values_accepted_by_entity_types_filter(self) -> None:
        from resolvekit import ResolutionContext, Resolver

        r = Resolver.lite()
        try:
            types = r.available_entity_types()
            ctx = ResolutionContext(entity_types=list(types))
            result = r.resolve("France", context=ctx)
            assert result.status.value == "resolved"
        finally:
            r.close()


def _geo_unions_have_members() -> bool:
    try:
        from resolvekit import Resolver

        r = Resolver.from_modules(
            module_ids=["geo.countries", "geo.continental_unions"]
        )
        try:
            return len(r.group("European Union").countries()) > 0
        finally:
            r.close()
    except Exception:
        return False


_UNIONS = _geo_unions_have_members()
unions = pytest.mark.skipif(
    not _UNIONS, reason="bundled continental-union membership data not available"
)


@unions
class TestRelationshipAsOfCoercion:
    @pytest.fixture(scope="class")
    def resolver(self):  # type: ignore[no-untyped-def]
        from resolvekit import Resolver

        r = Resolver.from_modules(
            module_ids=["geo.countries", "geo.continental_unions"]
        )
        yield r
        r.close()

    def test_group_accepts_iso_string(self, resolver: Any) -> None:
        from_str = resolver.group("European Union", as_of="2020-01-01")
        from_date = resolver.group("European Union", as_of=date(2020, 1, 1))
        assert from_str == from_date

    def test_group_bad_date_raises(self, resolver: Any) -> None:
        with pytest.raises(ValueError, match="not a valid ISO date"):
            resolver.group("European Union", as_of="not-a-date")

    def test_groups_accepts_iso_string(self, resolver: Any) -> None:
        # An ISO date string is accepted.
        assert resolver.groups("EU", member="France", as_of="2020-01-01")
