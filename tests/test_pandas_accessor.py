"""Tests for the opt-in pandas accessor.

Verifies:
- Accessing ``.resolvekit`` before ``import resolvekit.pandas`` raises
  ``AttributeError``.
- After the import, the accessor is registered and ``resolve()`` works.
- Registration is idempotent (calling ``register()`` twice is safe).
"""

from __future__ import annotations

import sys

import pytest

pd = pytest.importorskip("pandas")


# ---------------------------------------------------------------------------
# Before opt-in: accessor must NOT be available
# ---------------------------------------------------------------------------


def test_accessor_not_available_before_import():
    """pd.Series.resolvekit should not exist before import resolvekit.pandas."""
    # Ensure the accessor is not already registered from a prior test.
    # We can't fully un-register it once registered, so we skip this test
    # if the integration module has already been imported.
    if (
        "resolvekit.pandas" in sys.modules
        or "resolvekit._pandas_integration" in sys.modules
    ):
        # Already registered in a prior test run — check idempotency instead.
        from resolvekit._pandas_integration import _REGISTERED

        assert _REGISTERED
        pytest.skip("accessor already registered from a previous test")

    s = pd.Series(["US", "DE"])
    with pytest.raises(AttributeError):
        _ = s.resolvekit  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# After opt-in: accessor is available
# ---------------------------------------------------------------------------


def test_accessor_available_after_import():
    """After ``import resolvekit.pandas``, the accessor must be available."""
    import resolvekit.pandas  # noqa: F401

    s = pd.Series(["US"])
    # Should not raise; accessor object is constructed
    acc = s.resolvekit
    assert acc is not None


# ---------------------------------------------------------------------------
# Registration is idempotent
# ---------------------------------------------------------------------------


def test_register_idempotent():
    from resolvekit._pandas_integration import register

    register()  # first call
    register()  # second call — should not raise or duplicate

    # The accessor should still work normally
    s = pd.Series(["US"])
    acc = s.resolvekit
    assert acc is not None


# ---------------------------------------------------------------------------
# bulk() method is available on accessor
# ---------------------------------------------------------------------------


def test_accessor_bulk_method_exists():
    import resolvekit.pandas  # noqa: F401

    s = pd.Series(["US"])
    acc = s.resolvekit
    assert hasattr(acc, "bulk")


# ---------------------------------------------------------------------------
# on_error propagation: caller mistakes must raise, not silently produce Nones
# ---------------------------------------------------------------------------


def test_resolve_bad_to_raises_unknown_code_system():
    """resolve(to='iso33') must raise UnknownCodeSystemError, not all-None."""
    import resolvekit.pandas  # noqa: F401
    from resolvekit.core.errors import UnknownCodeSystemError

    s = pd.Series(["France"])
    with pytest.raises(UnknownCodeSystemError):
        s.resolvekit.resolve(to="iso33")


def test_resolve_bad_domain_raises_unknown_domain():
    """resolve(domain='bad_xyz') must raise UnknownDomainError, not all-None."""
    import resolvekit.pandas  # noqa: F401
    from resolvekit.core.errors import UnknownDomainError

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
    """resolve(to='iso3') with valid args must return correct codes."""
    import resolvekit.pandas  # noqa: F401

    s = pd.Series(["France", "Germany"])
    result = s.resolvekit.resolve(to="iso3")
    assert isinstance(result, pd.Series)
    assert result.tolist() == ["FRA", "DEU"]
    chain = s.resolvekit.resolve(to=["iso3", "name"])
    assert chain.tolist() == ["FRA", "DEU"]
    unmatched = pd.Series(["zzznotacountry"])
    for call in (unmatched.resolvekit.resolve, unmatched.resolvekit.bulk):
        assert call(to="iso3", fill_value="?").tolist() == ["?"]


def test_resolve_on_error_null_returns_none_rows():
    """Row errors can return null while configuration errors still raise."""
    import resolvekit.pandas  # noqa: F401
    from resolvekit.core.errors import UnknownCodeSystemError

    s = pd.Series(["France", True], dtype=object)
    result = s.resolvekit.resolve(to="iso3", on_error="null")
    assert result.tolist() == ["FRA", None]
    with pytest.raises(UnknownCodeSystemError, match="bad_sys"):
        s.resolvekit.resolve(to="iso3", from_system="bad_sys", on_error="null")


def test_accessor_passes_the_crosswalk():
    import resolvekit.pandas  # noqa: F401
    from resolvekit import Crosswalk

    column = pd.Series(["Reviewed", "France"])
    crosswalk = Crosswalk.from_dict({"Reviewed": "country/PER"})
    for call in (column.resolvekit.resolve, column.resolvekit.bulk):
        assert call(to="iso3", crosswalk=crosswalk).tolist() == ["PER", "FRA"]


def test_bulk_on_error_default_is_raise():
    """bulk() must default on_error='raise', not 'null'."""
    import resolvekit.pandas  # noqa: F401
    from resolvekit.core.errors import UnknownCodeSystemError

    s = pd.Series(["France"])
    with pytest.raises(UnknownCodeSystemError):
        s.resolvekit.bulk(to="iso33")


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
        assert series.resolvekit.resolve(to="name").tolist() == [None]
        with rk.override(countries):
            assert series.resolvekit.resolve(to="name").tolist() == ["France"]
        assert series.resolvekit.resolve(to="name").tolist() == [None]


def test_accessor_preserves_raw_default_with_configured_output():
    import resolvekit as rk
    import resolvekit.pandas

    with (
        rk.Resolver.from_modules(
            module_ids=["geo.countries"], default_to="iso3", warm=False
        ) as resolver,
        rk.override(resolver),
    ):
        result = pd.Series(["France"]).resolvekit.bulk()
        assert result.source[0].entity_id == "country/FRA"


def test_accessor_admits_the_whole_batch_before_close(monkeypatch):
    import resolvekit as rk
    import resolvekit.pandas

    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        rk.override(resolver),
    ):
        resolve_inner = resolver._resolve_inner

        def close_on_first_row(text, **options):
            if text == "France":
                resolver.close()
            return resolve_inner(text, **options)

        monkeypatch.setattr(resolver, "_resolve_inner", close_on_first_row)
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
        assert accessor.resolve(to="ref", **rule).tolist() == [expected]
        assert accessor.bulk(to="ref", **rule).tolist() == [expected]


def test_the_terms_warning_points_at_the_callers_line():
    import resolvekit as rk
    import resolvekit.pandas

    scope = rk.ResolutionContext(parent_ids=["groups/IMF.Region.SSA"])
    column = pd.Series(["Kenya", "Ghana"])
    for ask in (column.resolvekit.resolve, column.resolvekit.bulk):
        with pytest.warns(rk.GroupTermsWarning) as caught:
            ask(to="iso3", context=scope)
        assert [warning.filename for warning in caught] == [__file__]
