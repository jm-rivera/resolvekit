"""Tests for the pandas accessor."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from resolvekit._core.util.pandas_text import text_dtype

pd = pytest.importorskip("pandas")


def test_register_idempotent():
    from resolvekit._pandas_integration import register

    register()
    register()  # must not raise or duplicate

    s = pd.Series(["US"])
    acc = s.resolvekit
    assert acc is not None


def test_bulk_names_its_replacement():
    with pytest.raises(AttributeError, match=r"use resolve\(\)"):
        _ = pd.Series(["US"]).resolvekit.bulk


def test_resolve_bad_to_raises_unknown_output():
    """resolve(to='iso33') must raise UnknownOutputError, not all-None."""
    import resolvekit.pandas  # noqa: F401
    from resolvekit._core.errors import UnknownOutputError

    s = pd.Series(["France"])
    with pytest.raises(UnknownOutputError):
        s.resolvekit.resolve(to="iso33")


def test_resolve_bad_domain_raises_unknown_domain():
    """resolve(domain='bad_xyz') must raise UnknownDomainError, not all-None."""
    import resolvekit.pandas  # noqa: F401
    from resolvekit._core.errors import UnknownDomainError

    s = pd.Series(["France"])
    with pytest.raises(UnknownDomainError):
        s.resolvekit.resolve(to="iso3", domain="bad_xyz")


def test_resolve_bad_on_ambiguous_raises_value_error():
    """resolve(on_ambiguous='typo') must raise ValueError for invalid param."""
    import resolvekit.pandas  # noqa: F401

    s = pd.Series(["France"])
    with pytest.raises(ValueError, match="on_ambiguous="):
        s.resolvekit.resolve(to="iso3", on_ambiguous="typo")


def test_resolve_valid_call_still_works():
    import resolvekit.pandas  # noqa: F401

    s = pd.Series(["France", "Germany"])
    result = s.resolvekit.resolve(to="iso3")
    assert isinstance(result, pd.Series)
    assert result.tolist() == ["FRA", "DEU"]
    chain = s.resolvekit.resolve(to=["iso3", "name"])
    assert chain.tolist() == ["FRA", "DEU"]
    unmatched = pd.Series(["zzznotacountry"])
    filled = unmatched.resolvekit.resolve("iso3", fill_value="?", on_no_match="null")
    assert filled.tolist() == ["?"]


def test_resolve_on_error_null_returns_none_rows():
    """Row errors can return null while configuration errors still raise."""
    import resolvekit.pandas  # noqa: F401
    from resolvekit._core.errors import UnknownCodeSystemError

    s = pd.Series(["France", True], dtype=object)
    result = s.resolvekit.resolve(to="iso3", on_error="null")
    assert result.isna().tolist() == [False, True]
    with pytest.raises(UnknownCodeSystemError, match="bad_sys"):
        s.resolvekit.resolve(to="iso3", from_system="bad_sys", on_error="null")


def test_resolve_without_an_output_returns_the_results():
    import resolvekit as rk
    import resolvekit.pandas

    result = pd.Series(["France", "zzz"]).resolvekit.resolve()
    assert isinstance(result, rk.BulkResult)
    assert [row.entity_id for row in result.source] == ["country/FRA", None]


def test_resolve_uses_the_resolver_that_is_passed():
    import resolvekit as rk
    import resolvekit.pandas

    column = pd.Series(["France"], index=[7], name="country")
    with rk.Resolver.from_records(
        [{"name": "France", "ref": "R1"}],
        name="name",
        codes=["ref"],
        entity_type="office",
        cache=False,
        warm=False,
    ) as offices:
        result = column.resolvekit.resolve("ref", resolver=offices)
        pd.testing.assert_series_equal(
            result, pd.Series(["R1"], index=[7], name="country", dtype=text_dtype())
        )


def test_resolve_uses_scoped_resolver():
    import resolvekit as rk
    import resolvekit.pandas

    series = pd.Series(["France"])
    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as countries,
        rk.Resolver.from_modules(
            module_ids=["geo.continents"], warm=False
        ) as continents,
        rk.override(continents),
    ):
        assert series.resolvekit.resolve(to="name", on_no_match="null").isna().all()
        with rk.override(countries):
            assert series.resolvekit.resolve(to="name").tolist() == ["France"]
        assert series.resolvekit.resolve(to="name", on_no_match="null").isna().all()


def test_accessor_admits_the_whole_batch_before_close(monkeypatch):
    import resolvekit as rk
    import resolvekit.pandas

    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        rk.override(resolver),
    ):
        resolve_inner = resolver._resolve_flow.resolve_row

        def close_on_first_row(text, **options):
            if text == "France":
                resolver.close()
            return resolve_inner(text, **options)

        monkeypatch.setattr(resolver._resolve_flow, "resolve_row", close_on_first_row)
        series = pd.Series(["France", "Italy"])
        assert series.resolvekit.resolve(to="iso3").tolist() == ["FRA", "ITA"]
        for later in (series, pd.Series(["Germany"]), series.iloc[:0]):
            with pytest.raises(RuntimeError, match="Resolver has been closed"):
                later.resolvekit.resolve(to="iso3", on_error="null")


@pytest.mark.parametrize(
    ("rule", "expected"),
    [({}, "B"), ({"prefer_types": "company"}, "A"), ({"prefer_types": None}, None)],
)
def test_resolver_preference_yields_to_the_call(rule, expected):
    import resolvekit as rk
    import resolvekit.pandas
    from resolvekit.capabilities import PreferTypes

    twins = [
        {"name": "Twin", "ref": "A", "kind": "company"},
        {"name": "Twin", "ref": "B", "kind": "fund"},
    ]
    with (
        rk.Resolver.from_records(
            twins,
            name="name",
            codes=["ref"],
            entity_type=rk.specs.Column("kind"),
            capabilities=[PreferTypes("fund")],
            cache=False,
            warm=False,
        ) as resolver,
        rk.override(resolver),
    ):
        accessor = pd.Series(["Twin"]).resolvekit
        [found] = accessor.resolve(to="ref", **rule, on_ambiguous="null")
        assert pd.isna(found) if expected is None else found == expected


def test_the_terms_warning_points_at_the_callers_line():
    import resolvekit as rk
    import resolvekit.pandas

    scope = rk.ResolutionContext(parent_ids=["groups/IMF.Region.SSA"])
    column = pd.Series(["Kenya", "Ghana"])
    with pytest.warns(rk.GroupTermsWarning) as caught:
        column.resolvekit.resolve("iso3", context=scope)
    assert [warning.filename for warning in caught] == [__file__]


def test_recipe_for_cells_that_hold_more_than_a_country():
    import resolvekit.pandas  # noqa: F401  # Adds the accessor.

    guide = Path(__file__).parents[1] / "docs/how-to/clean-a-dataframe-column.md"
    text = guide.read_text(encoding="utf-8")
    section = text[text.index("## Cells that hold more than a country") :]
    recipe = re.search(r"^```python\n(.*?)^```$", section, re.M | re.S)
    assert recipe is not None
    namespace: dict[str, object] = {}
    exec(recipe[1], namespace)

    codes = namespace["df"].set_index("area")["iso3"].dropna()
    assert codes.to_dict() == {"Kenya": "KEN", "DRC (Goma)": "COD", "Syria - NW": "SYR"}
