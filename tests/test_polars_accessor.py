"""Tests for the opt-in polars accessor.

Verifies:
- The ``resolvekit`` namespace is not available before ``import resolvekit.polars``.
- After the import, the namespace is registered and ``translate()`` is present.
- Registration is idempotent.
"""

from __future__ import annotations

import pickle
import sys
import warnings

import pytest

from resolvekit import Crosswalk
from resolvekit.errors import CrosswalkError, ResolutionError
from resolvekit.types import ResolutionStatus

pl = pytest.importorskip("polars")
cs = pytest.importorskip("polars.selectors")
np = pytest.importorskip("numpy")


# ---------------------------------------------------------------------------
# Before opt-in: namespace must NOT be available
# ---------------------------------------------------------------------------


def test_namespace_not_available_before_import():
    """pl.Expr.resolvekit should not exist before import resolvekit.polars."""
    if (
        "resolvekit.polars" in sys.modules
        or "resolvekit._polars_integration" in sys.modules
    ):
        from resolvekit._polars_integration import _REGISTERED

        assert _REGISTERED
        pytest.skip("namespace already registered from a previous test")

    expr = pl.col("country")
    with pytest.raises(AttributeError):
        _ = expr.resolvekit  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# After opt-in: namespace is available
# ---------------------------------------------------------------------------


def test_namespace_available_after_import():
    """After ``import resolvekit.polars``, the namespace must be available."""
    import resolvekit.polars  # noqa: F401

    expr = pl.col("country")
    ns = expr.resolvekit
    assert ns is not None


# ---------------------------------------------------------------------------
# resolve() method exists
# ---------------------------------------------------------------------------


def test_namespace_has_resolve():
    import resolvekit.polars  # noqa: F401

    expr = pl.col("country")
    assert hasattr(expr.resolvekit, "resolve")


# ---------------------------------------------------------------------------
# Registration is idempotent
# ---------------------------------------------------------------------------


def test_register_idempotent():
    from resolvekit._polars_integration import register

    register()
    register()  # second call must be safe

    expr = pl.col("country")
    ns = expr.resolvekit
    assert ns is not None


# ---------------------------------------------------------------------------
# resolve() produces an Expr
# ---------------------------------------------------------------------------


def test_resolve_returns_expr():
    import resolvekit.polars  # noqa: F401

    expr = pl.col("country").resolvekit.resolve(to="iso3")
    assert isinstance(expr, pl.Expr)


# ---------------------------------------------------------------------------
# on_error propagation: caller mistakes must raise, not silently produce Nones
# ---------------------------------------------------------------------------


def test_resolve_valid_call_returns_string_column():
    """resolve(to='iso3') with valid args must return correct codes as strings."""
    import resolvekit.polars  # noqa: F401

    df = pl.DataFrame({"country": ["France", "Germany", None]})
    result = df.with_columns(
        pl.col("country").resolvekit.resolve(to="iso3").alias("iso3")
    )
    assert result["iso3"].to_list() == ["FRA", "DEU", None]
    chain = df.select(pl.col("country").resolvekit.resolve(to=["iso3", "name"]))
    assert chain["country"].to_list() == ["FRA", "DEU", None]
    filled = pl.DataFrame({"country": ["zzznotacountry"]}).select(
        pl.col("country").resolvekit.resolve(to="iso3", fill_value="?")
    )
    assert filled["country"].to_list() == ["?"]


def test_resolve_accepts_attributes_of_the_loaded_data():
    import resolvekit as rk
    import resolvekit.polars
    from resolvekit.core.errors import UnknownCodeSystemError, UnknownOutputError

    records = [{"name": "Aster Boats", "fleet": 7}, {"name": "Birch Boats"}]
    frame = pl.DataFrame({"q": ["Aster Boats", "Birch Boats"]})
    with (
        rk.Resolver.from_records(
            records, name="name", attrs=["fleet"], cache=False, warm=False
        ) as resolver,
        rk.override(resolver),
    ):
        resolve = pl.col("q").resolvekit.resolve
        assert frame.select(resolve(to="fleet"))["q"].to_list() == ["7", None]
        chain = frame.select(resolve(to=["fleet", "name"]))
        assert chain["q"].to_list() == ["7", "Birch Boats"]
        with pytest.raises(UnknownCodeSystemError):
            resolve(to="fleat")
        for to in (["fleat"], "name:"):
            with pytest.raises(UnknownOutputError):
                resolve(to=to)


def test_resolve_bad_to_raises_unknown_code_system():
    """resolve(to='iso33') must raise UnknownCodeSystemError, not all-None."""
    import resolvekit.polars  # noqa: F401
    from resolvekit.core.errors import UnknownCodeSystemError

    df = pl.DataFrame({"country": ["France"]})
    with pytest.raises(UnknownCodeSystemError):
        df.with_columns(pl.col("country").resolvekit.resolve(to="iso33").alias("out"))


def test_resolve_validates_policy_before_pivot_before_domain_and_context():
    import resolvekit.polars  # noqa: F401
    from resolvekit.core.errors import UnknownCodeSystemError, UnknownDomainError

    resolve = pl.col("country").resolvekit.resolve
    options = {"domain": "bad_xyz", "context": {"unknown_key": True}}
    with pytest.raises(ValueError, match="on_error="):
        resolve(to="aliases", on_error="typo", on_ambiguous="typo", **options)
    with pytest.raises(ValueError, match="on_ambiguous="):
        resolve(to="aliases", on_ambiguous="typo", **options)
    with pytest.raises(ValueError, match="not_found="):
        resolve(to="aliases", not_found="typo", **options)
    with pytest.raises(UnknownCodeSystemError):
        resolve(to="aliases", **options)
    with pytest.raises(UnknownDomainError):
        resolve(to="iso3", **options)


def test_resolve_bad_domain_raises_unknown_domain():
    """resolve(domain='bad_xyz') must raise UnknownDomainError, not all-None."""
    import resolvekit.polars  # noqa: F401
    from resolvekit.core.errors import UnknownDomainError

    df = pl.DataFrame({"country": ["France"]})
    with pytest.raises(UnknownDomainError):
        df.with_columns(
            pl.col("country")
            .resolvekit.resolve(to="iso3", domain="bad_xyz")
            .alias("out")
        )


def test_resolve_bad_on_ambiguous_raises_value_error():
    """resolve(on_ambiguous='typo') must raise ValueError for invalid param."""
    import resolvekit.polars  # noqa: F401

    df = pl.DataFrame({"country": ["France"]})
    with pytest.raises(ValueError, match="on_ambiguous="):
        df.with_columns(
            pl.col("country")
            .resolvekit.resolve(to="iso3", on_ambiguous="typo")
            .alias("out")
        )


def test_resolve_on_error_null_returns_none_rows():
    """Row errors can return null while configuration errors still raise."""
    import resolvekit.polars  # noqa: F401
    from resolvekit.core.errors import UnknownCodeSystemError

    df = pl.DataFrame({"country": [True]})
    result = df.with_columns(
        pl.col("country").resolvekit.resolve(to="iso3", on_error="null").alias("out")
    )
    assert result["out"].to_list() == [None]
    with pytest.raises(UnknownCodeSystemError, match="bad_sys"):
        pl.col("country").resolvekit.resolve(
            to="iso3", from_system="bad_sys", on_error="null"
        )


def test_resolve_on_error_keep_preserves_expression_string_dtype():
    import resolvekit.polars  # noqa: F401

    df = pl.DataFrame({"country": [True]})
    result = df.with_columns(
        pl.col("country").resolvekit.resolve(to="iso3", on_error="keep").alias("out")
    )
    assert result["out"].dtype == pl.String
    assert result["out"].to_list() == ["True"]


def test_resolve_on_error_default_is_raise():
    """resolve() must default on_error='raise', not 'null'."""
    import resolvekit.polars  # noqa: F401
    from resolvekit.core.errors import UnknownCodeSystemError

    df = pl.DataFrame({"country": ["France"]})
    with pytest.raises(UnknownCodeSystemError):
        df.with_columns(pl.col("country").resolvekit.resolve(to="iso33").alias("out"))


@pytest.mark.parametrize("mode", ["empty", "uniform", "mixed"])
def test_lazy_expression_captures_context_and_domains(mode, monkeypatch):
    import resolvekit.polars  # noqa: F401
    from resolvekit import Resolver
    from resolvekit.types import RoutingMode

    context = {} if mode == "empty" else {"entity_types": {"geo.country"}}
    if mode == "mixed":
        context["as_of"] = pl.col("when")
        context["country"] = pl.col("hint")

    with Resolver.from_modules(
        module_ids=["geo.countries"], routing_mode=RoutingMode.EXPLICIT, warm=False
    ) as resolver:
        monkeypatch.setattr("resolvekit._convenience._get_default", lambda: resolver)
        domains = ["geo"]
        frame = pl.LazyFrame(
            {
                "hint": [None, None],
                "country": ["France", "Italy"],
                "when": ["2020-01-01", "2021-01-01"],
            }
        )
        expr = pl.col("country").resolvekit.resolve(
            to="iso3", context=context, domain=domains
        )
        plan = frame.select(expr.alias("result"))
        assert plan.collect()["result"].to_list() == ["FRA", "ITA"]

        context.clear()
        context["entity_types"] = {"geo.city"}
        assert plan.collect()["result"].to_list() == ["FRA", "ITA"]
        domains[:] = ["invalid"]
        assert plan.collect()["result"].to_list() == ["FRA", "ITA"]


def test_lazy_policy_hint_and_unknown_context_are_eager():
    import resolvekit.polars  # noqa: F401
    from resolvekit.core.errors import UnknownContextKeyError

    resolve = pl.col("country").resolvekit.resolve
    with pytest.raises(ValueError, match="on_error=None"):
        resolve(to="iso3", on_error=None)
    with pytest.raises(ValueError, match="on_ambiguous=42"):
        resolve(to="iso3", on_ambiguous=42)
    with pytest.raises(ValueError, match="did you mean 'raise'"):
        resolve(to="iso3", on_error="rais")
    with pytest.raises(UnknownContextKeyError):
        resolve(to="iso3", context={"not_a_key": pl.col("country")})
    with pytest.raises(ValueError, match="timeout"):
        resolve(to="iso3", timeout=0)
    with pytest.raises(ValueError, match="crosswalk="):
        resolve(
            to="iso3",
            context={"country": pl.col("country")},
            crosswalk=Crosswalk.from_dict({}),
        )


def test_resolve_passes_the_crosswalk_and_the_budget():
    import resolvekit.polars  # noqa: F401

    frame = pl.DataFrame({"country": ["Reviewed", "France"]})
    crosswalk = Crosswalk.from_dict({"Reviewed": "country/PER"})
    for timeout, expected in ((None, ["PER", "FRA"]), (1e-12, ["PER", None])):
        column = pl.col("country").resolvekit.resolve(
            to="iso3", crosswalk=crosswalk, timeout=timeout, on_error="null"
        )
        assert frame.select(column)["country"].to_list() == expected


def test_resolve_errors_keep_their_attributes():
    import resolvekit.polars  # noqa: F401

    frame = pl.DataFrame({"country": ["Nope"]})
    resolve = pl.col("country").resolvekit.resolve
    unknown = Crosswalk.from_dict({"Nope": "country/ZZZ"})
    with pytest.raises(CrosswalkError, match="country/ZZZ") as crosswalk_error:
        frame.select(resolve(to="iso3", crosswalk=unknown))
    assert crosswalk_error.value.offenders == ["country/ZZZ"]
    with pytest.raises(ResolutionError, match="Nope") as error:
        frame.select(resolve(to="iso3", not_found="raise"))
    assert error.value.status is ResolutionStatus.NO_MATCH
    reloaded = pickle.loads(pickle.dumps(error.value))
    assert type(reloaded) is ResolutionError
    assert reloaded.status is ResolutionStatus.NO_MATCH


def test_lazy_resolve_captures_scoped_resolver():
    import resolvekit as rk
    import resolvekit.polars

    frame = pl.DataFrame({"country": ["France"]}).lazy()
    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as countries,
        rk.Resolver.from_modules(
            module_ids=["geo.continents"], warm=False
        ) as continents,
        rk.override(continents),
    ):
        without_countries = frame.select(
            pl.col("country").resolvekit.resolve(to="name")
        )
        with rk.override(countries):
            with_countries = frame.select(
                pl.col("country").resolvekit.resolve(to="name")
            )
        assert without_countries.collect().get_column("country").to_list() == [None]
        assert with_countries.collect().get_column("country").to_list() == ["France"]


def test_lazy_context_keeps_source_name_and_broadcasts_scalar_expression():
    import resolvekit as rk
    import resolvekit.polars

    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        rk.override(resolver),
    ):
        frame = pl.LazyFrame({"__ctx_as_of": ["France", "Italy"]})
        expr = pl.col("__ctx_as_of").resolvekit.resolve(
            to="iso3", context={"as_of": pl.lit("2020-01-01")}
        )
        assert frame.with_columns(expr).collect().to_dict(as_series=False) == {
            "__ctx_as_of": ["FRA", "ITA"]
        }


@pytest.mark.parametrize("as_series", [False, True])
def test_lazy_materialized_context_requires_exact_length(as_series):
    import resolvekit as rk
    import resolvekit.polars

    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        rk.override(resolver),
    ):
        dates = ["2020-01-01"]
        hint = pl.Series(dates) if as_series else dates
        plan = pl.LazyFrame({"q": ["France", "Italy"]}).select(
            pl.col("q").resolvekit.resolve(to="iso3", context={"as_of": hint})
        )
        with pytest.raises(ValueError, match=r"context\['as_of'\] length 1 != 2"):
            plan.collect()


def test_lazy_materialized_context_preserves_types_for_row_validation():
    import resolvekit as rk
    import resolvekit.polars

    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        rk.override(resolver),
    ):
        expr = pl.col("q").resolvekit.resolve(
            to="iso3", context={"as_of": ["2020-01-01", False]}, on_error="null"
        )
        plan = pl.LazyFrame({"q": ["France", "Italy"]}).select(expr.alias("q"))
        assert plan.collect()["q"].to_list() == ["FRA", None]


def test_lazy_batch_admission_survives_close_and_rejects_later_calls(monkeypatch):
    import resolvekit as rk
    import resolvekit.polars

    with rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        with rk.override(resolver):
            expr = pl.col("q").resolvekit.resolve(to="iso3", on_error="null")
        plan = pl.LazyFrame({"q": ["France", "Italy"]}).select(expr)
        resolve_inner = resolver._resolve_inner

        def close_on_first_row(text, **options):
            if text == "France":
                resolver.close()
            return resolve_inner(text, **options)

        monkeypatch.setattr(resolver, "_resolve_inner", close_on_first_row)
        assert plan.collect()["q"].to_list() == ["FRA", "ITA"]
        later = (
            plan,
            pl.LazyFrame({"q": ["Germany"]}).select(expr),
            pl.LazyFrame(schema={"q": pl.String}).select(expr),
        )
        for closed_plan in later:
            with pytest.raises(RuntimeError, match="Resolver has been closed"):
                closed_plan.collect()


def test_lazy_materialized_context_matches_multi_chunk_input(monkeypatch):
    import resolvekit as rk
    import resolvekit.polars

    frame = pl.concat([pl.DataFrame({"q": ["France", "Italy"]})] * 2, rechunk=False)
    assert frame["q"].n_chunks() > 1
    context = {"entity_types": [["geo.country"], ["geo.city"]] * 2}
    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        rk.override(resolver),
    ):
        calls = []
        bulk = resolver.bulk

        def counted_bulk(*, values, **options):
            calls.append(values)
            return bulk(values=values, **options)

        monkeypatch.setattr(resolver, "bulk", counted_bulk)
        plan = frame.lazy().select(
            pl.col("q").resolvekit.resolve(to="iso3", context=context)
        )
        assert plan.collect(engine="streaming")["q"].to_list() == ["FRA", None] * 2
        assert calls == [["France", "Italy"] * 2]


def test_lazy_callback_resolves_in_a_forked_child(monkeypatch):
    import multiprocessing

    import resolvekit as rk
    import resolvekit.polars

    if "fork" not in multiprocessing.get_all_start_methods():
        pytest.skip("fork is unavailable")

    callback = None

    def capture_callback(expr, function, **options):
        nonlocal callback
        callback = function
        return expr

    # Exercise the actual callback after fork without forking Polars' executor.
    monkeypatch.setattr(pl.Expr, "map_batches", capture_callback)
    series = pl.Series("q", ["France"])
    with rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        with rk.override(resolver):
            pl.col("q").resolvekit.resolve(to="iso3", on_error="null")
        assert callback is not None
        assert callback(series).to_list() == ["FRA"]

        def child():
            assert callback(series).to_list() == ["FRA"]

        process = multiprocessing.get_context("fork").Process(target=child)
        process.start()
        try:
            process.join(timeout=10)
            if process.is_alive():
                process.kill()
                process.join()
                pytest.fail("resolution callback stalled after fork")
            assert process.exitcode == 0
        finally:
            process.close()


@pytest.mark.parametrize("column", ["position", "regex"])
def test_lazy_context_keeps_names_of_schema_resolved_source_expressions(column):
    import resolvekit as rk
    import resolvekit.polars

    frame = pl.LazyFrame({"hint": ["2020-01-01"], "__ctx_as_of": ["France"]})
    source = pl.nth(1) if column == "position" else pl.col("^__ctx_as_of$")
    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        rk.override(resolver),
    ):
        resolved = source.resolvekit.resolve(
            to="iso3", context={"as_of": pl.col("hint")}
        )
        assert frame.with_columns(resolved).collect().to_dict(as_series=False) == {
            "hint": ["2020-01-01"],
            "__ctx_as_of": ["FRA"],
        }
        assert frame.select(resolved.alias("result")).collect().to_dict(
            as_series=False
        ) == {"result": ["FRA"]}


@pytest.mark.parametrize(
    ("source", "name"),
    [
        (pl.nth(1).name.suffix("_iso"), "q_iso"),
        (pl.col("^q$").name.suffix("_iso"), "q_iso"),
        (pl.col("^q$").name.to_uppercase(), "Q"),
        (cs.ends_with("q").name.suffix("_iso"), "q_iso"),
    ],
)
def test_lazy_context_keeps_renames_of_schema_resolved_expressions(source, name):
    import resolvekit as rk
    import resolvekit.polars

    frame = pl.LazyFrame({"h": ["2020-01-01"], "q": ["France"]})
    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        rk.override(resolver),
    ):
        plan = frame.with_columns(
            source.resolvekit.resolve(to="iso3", context={"as_of": pl.col("h")})
        )
        assert plan.collect_schema().names() == ["h", "q", name]
        assert plan.collect().to_dict(as_series=False) == {
            "h": ["2020-01-01"],
            "q": ["France"],
            name: ["FRA"],
        }


def test_lazy_context_rejects_multiple_input_columns():
    import resolvekit as rk
    import resolvekit.polars

    frame = pl.DataFrame({"a": ["France"], "b": ["Italy"]})
    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        rk.override(resolver),
    ):
        expr = pl.col("a", "b").resolvekit.resolve(
            to="iso3", context={"as_of": pl.lit("2020-01-01")}
        )
        with pytest.raises(ValueError, match="single input column"):
            frame.select(expr)


@pytest.mark.parametrize("surface", ["polars", "bulk"])
@pytest.mark.parametrize(
    "as_of",
    [
        np.array(["2020-01-01", "NaT"], dtype="datetime64[ns]"),
        list(np.array(["2020-01-01", "NaT"], dtype="datetime64[ns]")),
        list(np.array(["2020-01-01", "NaT"], dtype="datetime64[D]")),
        np.array(list(np.array(["2020-01-01", "NaT"], "datetime64[ns]")), dtype=object),
    ],
    ids=["ns-array", "ns-scalars", "day-scalars", "object-array"],
)
def test_numpy_datetime_context(as_of, surface):
    import resolvekit as rk
    import resolvekit.polars

    values = ["France", "Italy"]
    context = {"as_of": as_of}
    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        rk.override(resolver),
    ):
        if surface == "bulk":
            result = list(resolver.bulk(values=values, to="iso3", context=context))
        else:
            expr = pl.col("q").resolvekit.resolve(to="iso3", context=context)
            result = pl.DataFrame({"q": values}).select(expr)["q"].to_list()
        assert result == ["FRA", "ITA"]


@pytest.mark.parametrize("surface", ["polars", "bulk"])
def test_two_dimensional_array_context(surface):
    import resolvekit as rk
    import resolvekit.polars

    values = ["France", "France"]
    context = {"entity_types": np.array([["geo.country"], ["geo.city"]])}
    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        rk.override(resolver),
    ):
        if surface == "bulk":
            result = list(resolver.bulk(values=values, to="iso3", context=context))
        else:
            expr = pl.col("q").resolvekit.resolve(to="iso3", context=context)
            result = pl.DataFrame({"q": values}).select(expr)["q"].to_list()
        assert result == ["FRA", None]


def test_zero_dimensional_array_context_is_rejected():
    import resolvekit as rk

    context = {"as_of": np.array("2020-01-01")}
    with (
        rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver,
        pytest.raises(ValueError, match="0-d array"),
    ):
        resolver.bulk(values=["France"], to="iso3", context=context)


@pytest.mark.parametrize(
    ("rule", "expected"),
    [({}, "B"), ({"prefer_types": "company"}, "A"), ({"prefer_types": None}, None)],
)
def test_resolver_preference_yields_to_the_call(rule, expected):
    import resolvekit as rk
    import resolvekit.polars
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
        frame = pl.DataFrame({"name": ["Twin"]})
        found = frame.select(pl.col("name").resolvekit.resolve(to="ref", **rule))
        assert found["name"].to_list() == [expected]


def test_the_terms_warning_points_at_the_line_of_the_expression():
    """Polars runs several expressions, and each group of rows, in other threads."""
    import resolvekit as rk
    import resolvekit.polars

    scope = rk.ResolutionContext(parent_ids=["groups/IMF.Region.SSA"])
    frame = pl.DataFrame({"a": ["Kenya", "Ghana"], "b": ["Chad", "Mali"], "g": [1, 2]})

    def expressions():
        return [
            pl.col("a").resolvekit.resolve(to="iso3", context=scope),
            pl.col("b").resolvekit.resolve(to="iso3", context=scope),
        ]

    first = expressions.__code__.co_firstlineno + 2
    for run in (
        lambda: frame.select(expressions()),
        lambda: frame.lazy().select(expressions()).collect(),
        lambda: frame.group_by("g").agg(expressions()),
    ):
        with pytest.warns(rk.GroupTermsWarning) as caught:
            run()
        assert {warning.filename for warning in caught} == {__file__}
        assert sorted(warning.lineno for warning in caught) == [first, first + 1]

    with warnings.catch_warnings():
        warnings.simplefilter("error", rk.GroupTermsWarning)
        [expression, _] = expressions()
        for _ in range(2):
            with pytest.raises(rk.GroupTermsWarning):
                frame.select(expression)
