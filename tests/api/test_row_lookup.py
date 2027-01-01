"""Public lookup contracts shared by scalar, view, and bulk calls."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterator
from importlib.resources import as_file, files
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from resolvekit import (
    AmbiguousResolutionError,
    ResolutionError,
    ResolutionStatus,
    ResolvekitWarning,
    Resolver,
    UnknownCodeSystemError,
)
from resolvekit._core.model import (
    CandidateSummary,
    MatchTier,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
)
from resolvekit._core.util.sentinel import SentinelBlocklist


@pytest.fixture(scope="module")
def countries() -> Iterator[Resolver]:
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        yield resolver


def _iso2_rows() -> list[tuple[str, str]]:
    database = files("resolvekit").joinpath("_data/geo/countries/entities.sqlite")
    with as_file(database) as path:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        try:
            return connection.execute(
                "SELECT value, entity_id FROM codes WHERE system='iso2' ORDER BY value"
            ).fetchall()
        finally:
            connection.close()


def _outcome(
    resolver: Resolver, values: list[str], index: int = 0, **options: Any
) -> tuple[str, str | None]:
    try:
        row = resolver.bulk(values=values, **options).source[index]
    except AmbiguousResolutionError:
        return "raised", None
    return row.status.value, row.entity_id


@pytest.mark.parametrize("casing", [str.upper, str.lower], ids=["upper", "lower"])
def test_implicit_iso2_rows_are_invariant_to_batch_neighbors(
    countries: Resolver, casing: Callable[[str], str]
) -> None:
    changed = []
    for code, _ in _iso2_rows():
        value = casing(code)
        alone = _outcome(countries, [value])
        if alone != _outcome(countries, [value, "Canada"]) or alone != _outcome(
            countries, ["Canada", value], 1
        ):
            changed.append(value)
    assert changed == []


def test_explicit_iso2_still_resolves_every_stored_code(countries: Resolver) -> None:
    for code, expected in _iso2_rows():
        for value in (code.upper(), code.lower()):
            assert _outcome(countries, [value], from_system="iso2") == (
                "resolved",
                expected,
            )
            assert countries.resolve_id(value, from_system="iso2") == expected


def test_output_format_does_not_change_input_meaning(countries: Resolver) -> None:
    assert countries.resolve("us").status is ResolutionStatus.NO_MATCH
    assert countries.resolve("us", to="iso3") is None
    assert countries.to("iso3").resolve("us") is None
    assert countries.bulk(values=["us"], to="iso3", on_no_match="null") == [None]


def test_views_coerce_input_and_context(countries: Resolver) -> None:
    view = countries.to("iso3")
    assert view.resolve(4, from_system="iso_numeric") == "AFG"
    assert view.resolve("France", context={"entity_types": {"geo.country"}}) == "FRA"


def test_explicit_system_can_match_textual_placeholder(countries: Resolver) -> None:
    assert countries.resolve("NA").status is ResolutionStatus.NO_MATCH
    assert countries.resolve("NA", to="iso3", from_system="iso2") == "NAM"


def test_explicit_scalar_applies_hard_constraints(countries: Resolver) -> None:
    admin_only = ResolutionContext(entity_types=frozenset({"geo.admin1"}))
    scalar = countries.resolve("FR", from_system="iso2", context=admin_only)
    assert scalar.status is ResolutionStatus.NO_MATCH
    assert scalar.entity_id is None


def test_explicit_bulk_applies_row_constraints_and_never_uses_names(
    countries: Resolver,
) -> None:
    bulk = countries.bulk(
        values=["FR", "French Republic", "FR"],
        from_system="iso2",
        context={"entity_types": pd.Series([None, None, {"geo.admin1"}])},
    )
    assert [row.entity_id for row in bulk.source] == ["country/FRA", None, None]
    assert [row.status for row in bulk.source] == [
        ResolutionStatus.RESOLVED,
        ResolutionStatus.NO_MATCH,
        ResolutionStatus.NO_MATCH,
    ]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("on_error", ["raise", "null", "keep"])
def test_typed_context_failures_are_row_local(
    countries: Resolver, reverse: bool, on_error: str
) -> None:
    rows = [("France", None), ("Canada", "None")]
    if reverse:
        rows.reverse()
    values, contexts = zip(*rows, strict=True)
    options: dict[str, Any] = {
        "values": values,
        "context": {"country": pd.Series(contexts, dtype=object)},
        "on_error": on_error,
    }
    if on_error == "raise":
        with pytest.raises(ValueError, match="cannot resolve country name"):
            countries.bulk(**options)
        return

    result = countries.bulk(**options)
    valid_index = values.index("France")
    invalid_index = values.index("Canada")
    assert result.source[valid_index].entity_id == "country/FRA"
    invalid = result.source[invalid_index]
    assert invalid.status is ResolutionStatus.ERROR
    assert invalid.reasons == (ReasonCode.INVALID_CONTEXT,)
    [rule] = invalid.explain().applied_rules
    assert f"position {invalid_index}" in rule
    assert "'None'" in rule
    assert result.values[invalid_index] == ("Canada" if on_error == "keep" else None)


@pytest.mark.parametrize("blank", [None, "", " ", float("nan"), pd.NA])
def test_a_blank_country_is_no_filter(countries: Resolver, blank: object) -> None:
    context = {"country": blank}
    column = {"country": pd.Series([blank], dtype=object)}
    assert countries.resolve("France", context=context).entity_id == "country/FRA"
    assert countries.bulk(["France"], context=column)[0].entity_id == "country/FRA"


def test_a_cell_of_a_list_key_can_be_one_text(countries: Resolver) -> None:
    for key, cells in (
        ("entity_types", ["geo.admin1", ["geo.country"], None]),
        ("parent_ids", ["Africa", ["Europe"], ""]),
    ):
        rows = countries.bulk(["France"] * 3, context={key: pd.Series(cells)})
        found = [row.entity_id for row in rows]
        assert found == [None, "country/FRA", "country/FRA"], key


def test_an_error_of_a_column_says_where_and_what_to_do(countries: Resolver) -> None:
    column = pd.Series(["France", b"France"], name="donor")
    with pytest.raises(TypeError, match="position 1 of column 'donor'"):
        countries.bulk(column, to="iso3")
    for values, advice in (
        (pa.array(["France"]), "values.to_pylist()"),
        (pa.table({"c": ["France"]}), "values['col_name'].to_pylist()"),
        (pd.Index(["France"]), "pd.Series(values)"),
        (pd.array(["France"]), "pd.Series(values)"),
    ):
        with pytest.raises(TypeError, match=re.escape(advice)):
            countries.bulk(values, to="iso3")


def test_keep_preserves_invalid_value_separately_from_missing_policy(
    countries: Resolver,
) -> None:
    result = countries.bulk(
        values=["France", True, "foobarbaz"],
        to="iso3",
        on_error="keep",
        on_no_match="null",
        fill_value="missing",
    )
    assert result == ["FRA", True, "missing"]


def test_invalid_system_raises_even_with_no_rows_to_resolve(
    countries: Resolver,
) -> None:
    for values in ([], [None]):
        with pytest.raises(UnknownCodeSystemError):
            countries.bulk(
                values=values,
                from_system="unknown-system",
                on_error="null",
            )
    with pytest.raises(UnknownCodeSystemError) as raised:
        countries.resolve("44000", from_system="oecd:channel")
    assert "org.channels" in str(raised.value.hint)


def test_explicit_code_collision_honors_scalar_and_bulk_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    records = [{"label": f"Finch {i}", "sku": "CF"} for i in range(12)]
    with Resolver.from_records(
        records, name="label", codes=["sku"], cache=False, warm=False
    ) as resolver:
        expected_ids = sorted(f"custom/{i}" for i in range(12))
        with pytest.raises(AmbiguousResolutionError) as direct:
            resolver.resolve("CF", from_system="sku")
        assert [
            candidate.entity_id for candidate in direct.value.candidates
        ] == expected_ids
        assert "This exact code has no ranked winner." in str(direct.value.hint)

        with pytest.raises(AmbiguousResolutionError) as looked_up:
            resolver.entity("CF", from_system="sku")
        assert looked_up.value.candidates == direct.value.candidates

        assert resolver.resolve_id("CF", from_system="sku", on_ambiguous="null") is None
        result = resolver.bulk(
            values=["CF", "CF"], from_system="sku", on_ambiguous="null"
        )
        assert result.values == [None, None]
        row = result.source[0]
        assert row is result.source[1]
        assert row.status is ResolutionStatus.AMBIGUOUS
        assert tuple(row.candidates) == tuple(direct.value.candidates[:10])

        for policy in ("raise", "best"):
            with pytest.raises(AmbiguousResolutionError) as scalar:
                resolver.resolve_id("CF", from_system="sku", on_ambiguous=policy)
            with pytest.raises(AmbiguousResolutionError) as bulk:
                resolver.bulk(values=["CF"], from_system="sku", on_ambiguous=policy)
            for error in (scalar.value, bulk.value):
                assert error.candidates == direct.value.candidates
                assert error.hint == direct.value.hint

        resolve_inner = resolver._resolve_flow.resolve_row

        def resolve_row(text: str, **options: Any) -> ResolutionResult:
            if text == "backend error":
                raise RuntimeError("later backend error")
            return resolve_inner(text, **options)

        monkeypatch.setattr(resolver._resolve_flow, "resolve_row", resolve_row)
        with pytest.raises(RuntimeError, match="later backend error"):
            resolver.bulk(
                values=["CF", "backend error"],
                from_system="sku",
                on_ambiguous="best",
                on_error="raise",
            )
        with pytest.raises(AmbiguousResolutionError) as caught:
            resolver.bulk(
                values=["CF", "backend error"],
                from_system="sku",
                on_ambiguous="best",
                on_error="null",
            )
        assert caught.value.candidates == direct.value.candidates


@pytest.mark.parametrize("has_candidates", [True, False])
def test_ranked_best_preserves_the_bulk_raw_decision(
    countries: Resolver, monkeypatch: pytest.MonkeyPatch, has_candidates: bool
) -> None:
    candidates = (
        (
            CandidateSummary(
                entity_id="country/FRA",
                pack_id="geo",
                match_tier=MatchTier.FUZZY,
                is_spelling_correction=True,
            ),
        )
        if has_candidates
        else ()
    )
    decision = ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS,
        candidates=candidates,
        match_tier=MatchTier.FTS,
    )
    monkeypatch.setattr(countries, "resolve", lambda *args, **kwargs: decision)
    monkeypatch.setattr(
        countries._resolve_flow, "resolve_row", lambda *args, **kwargs: decision
    )
    get_entity = countries._code_lookup.get_entity
    hydration: list[tuple[str | None, str]] = []

    def hydrate(pack_id: str | None, entity_id: str) -> Any:
        hydration.append((pack_id, entity_id))
        return get_entity(pack_id, entity_id)

    monkeypatch.setattr(countries._code_lookup, "get_entity", hydrate)

    expected_id = "country/FRA" if has_candidates else None
    assert countries.resolve_id("ranked", on_ambiguous="best") == expected_id
    with pytest.raises(AmbiguousResolutionError) as scalar:
        countries.resolve_id("ranked", on_ambiguous="raise")
    with pytest.raises(AmbiguousResolutionError) as bulk:
        countries.bulk(values=["ranked"], on_ambiguous="raise")
    assert tuple(scalar.value.candidates) == tuple(bulk.value.candidates) == candidates

    result = countries.bulk(values=["ranked", "ranked"], on_ambiguous="best", to=None)
    assert all(row is decision for row in result.source)
    assert decision.status is ResolutionStatus.AMBIGUOUS
    assert decision.entity_id is None
    assert not hydration
    if not has_candidates:
        assert result.values == [None, None]
        return

    display = result.values[0]
    assert display is result.values[1]
    assert display.status is ResolutionStatus.RESOLVED
    assert display.entity_id == expected_id
    assert (display.match_tier, display.is_spelling_correction) == (
        MatchTier.FUZZY,
        True,
    )
    assert display._raw_decision is decision

    with pytest.warns(UserWarning, match="2 rows .* read as France"):
        codes = countries.bulk(
            values=["ranked", "ranked"], on_ambiguous="best", to="iso3"
        )
    assert codes == ["FRA", "FRA"]
    assert hydration == [("geo", "country/FRA")]


def test_explicit_lookup_honors_deadline(
    countries: Resolver, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Simulate both clock reads landing in a single tick on Windows.
    monkeypatch.setattr("time.monotonic", lambda: 10.0)
    scalar = countries.resolve("FR", from_system="iso2", timeout=1e-12)
    assert scalar.status is ResolutionStatus.ERROR
    assert scalar.reasons == (ReasonCode.TIMEOUT,)


def test_bulk_timeout_follows_on_error() -> None:
    with Resolver.from_modules(
        module_ids=["geo.countries"], default_timeout=1e-12, warm=False
    ) as resolver:
        result = resolver.bulk(values=["FR"], from_system="iso2", on_error="null")
        assert result.values == [None]
        assert result.source[0].status is ResolutionStatus.ERROR
        assert result.source[0].reasons == (ReasonCode.TIMEOUT,)
        with pytest.raises(ResolutionError):
            resolver.bulk(values=["FR"], from_system="iso2", on_error="raise")
        with pytest.warns(ResolvekitWarning, match="2 rows .*time: 'FR'; 'DE'"):
            assert resolver.bulk(
                ["FR", "DE"], to="iso3", from_system="iso2", on_error="warn"
            ) == [None, None]


def test_exact_codes_use_each_pack_normalizer_and_keep_origin() -> None:
    def build(domain: str, label: str) -> Resolver:
        return Resolver.from_records(
            [{"label": label, "duns": "12-345"}],
            domain=domain,
            name="label",
            codes=["duns"],
            cache=False,
            warm=False,
        )

    with build("custom", "Copper Finch") as custom, build("org", "Magpie") as org:
        paths = [
            custom._loaded_modules["custom"][0].base_path,
            org._loaded_modules["org"][0].base_path,
        ]
        for order in (paths, list(reversed(paths))):
            with Resolver.from_datapacks(datapack_paths=order, warm=False) as resolver:
                row = resolver.bulk(values=["12-345"], from_system="duns").source[0]
                assert row.status is ResolutionStatus.AMBIGUOUS
                assert {(c.pack_id, c.entity_id) for c in row.candidates} == {
                    ("custom", "custom/0"),
                    ("org", "org/0"),
                }


def test_diagnostics_respect_the_implicit_sentinel() -> None:
    with Resolver.from_modules(
        module_ids=["geo.countries"],
        sentinel_blocklist=SentinelBlocklist(extra={"France"}),
        warm=False,
    ) as resolver:
        result = resolver.resolve("France")
        for shown in (result, result.explain()):
            assert shown.status is ResolutionStatus.NO_MATCH
            assert tuple(shown.reasons) == (ReasonCode.SENTINEL_BLOCKED,)


def test_polars_keeps_invalid_values_with_their_type(countries: Resolver) -> None:
    pl = pytest.importorskip("polars")
    values = pl.Series(values=[True, "France"], dtype=pl.Object)
    result = countries.bulk(values=values, on_error="keep")
    for column in (
        result.to("iso3"),
        countries.bulk(values=values, to="iso3", on_error="keep"),
    ):
        assert column.dtype == pl.Object
        assert column.to_list() == [True, "FRA"]
    kept = countries.bulk(values=values[:1], to="iso3", on_error="keep")
    assert kept.dtype == pl.Object


def test_nullable_pandas_context_matches_null_context(countries: Resolver) -> None:
    result = countries.bulk(
        values=["France", "Canada"],
        context={"country": pd.Series([pd.NA, "None"], dtype="string")},
        on_error="null",
    )
    assert result.source[0].entity_id == "country/FRA"
    assert result.source[1].status is ResolutionStatus.ERROR


@pytest.mark.parametrize("missing", [None, float("nan"), pd.NaT, pd.NA])
def test_a_missing_value_in_an_array_gives_no_hint(countries, missing):
    rows = countries.bulk(
        values=["France", missing],
        context={"country": np.array([missing, missing], dtype=object)},
    ).source
    assert rows[0].entity_id == "country/FRA"
    assert rows[1].reasons == countries.resolve(missing).reasons
