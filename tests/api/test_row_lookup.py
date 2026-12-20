"""Public lookup contracts shared by scalar, view, and bulk calls."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from importlib.resources import as_file, files
from typing import Any

import pytest

from resolvekit import (
    AmbiguousResolutionError,
    Crosswalk,
    ResolutionError,
    ResolutionStatus,
    Resolver,
    UnknownCodeSystemError,
)
from resolvekit.core.model import ReasonCode, ResolutionContext
from resolvekit.core.util.sentinel import SentinelBlocklist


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
    assert countries.bulk(values=["us"], to="iso3") == [None]


def test_views_coerce_input_and_context(countries: Resolver) -> None:
    view = countries.to("iso3")
    assert view.resolve(4) == "AFG"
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
        context={"entity_types": [None, None, {"geo.admin1"}]},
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
        "context": {"country": list(contexts)},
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
    assert result.source[invalid_index].status is ResolutionStatus.ERROR
    assert result.values[invalid_index] == ("Canada" if on_error == "keep" else None)


def test_keep_preserves_invalid_value_separately_from_missing_policy(
    countries: Resolver,
) -> None:
    result = countries.bulk(
        values=["France", True, "foobarbaz"],
        to="iso3",
        output="record",
        on_error="keep",
        not_found="missing",
    )
    assert [row["value"] for row in result.values] == ["FRA", True, "missing"]
    assert result.source[1].status is ResolutionStatus.ERROR
    assert result.source[2].status is ResolutionStatus.NO_MATCH


def test_invalid_system_raises_even_with_no_rows_to_resolve(
    countries: Resolver,
) -> None:
    for values, crosswalk in (
        ([], None),
        ([None], None),
        (["France"], Crosswalk.from_dict({"France": "country/FRA"})),
    ):
        with pytest.raises(UnknownCodeSystemError):
            countries.bulk(
                values=values,
                from_system="unknown-system",
                crosswalk=crosswalk,
                on_error="null",
            )


def test_explicit_code_collision_honors_bulk_policy() -> None:
    records = [{"label": "Copper Finch", "sku": "CF"}, {"label": "Magpie", "sku": "CF"}]
    with Resolver.from_records(
        records, name="label", codes=["sku"], cache=False, warm=False
    ) as resolver:
        with pytest.raises(AmbiguousResolutionError):
            resolver.resolve("CF", from_system="sku")

        result = resolver.bulk(values=["CF"], from_system="sku", on_ambiguous="null")
        assert result.values == [None]
        row = result.source[0]
        assert row.status is ResolutionStatus.AMBIGUOUS
        assert {candidate.entity_id for candidate in row.candidates} == {
            "custom/0",
            "custom/1",
        }

        for policy in ("raise", "best"):
            with pytest.raises(AmbiguousResolutionError):
                resolver.bulk(values=["CF"], from_system="sku", on_ambiguous=policy)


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
        assert resolver.resolve("France").reasons == (ReasonCode.SENTINEL_BLOCKED,)
        detailed = resolver.resolve_detailed("France").result
        explained = resolver.resolve_explained("France").result
        for result in (detailed, explained):
            assert result.status is ResolutionStatus.NO_MATCH
            assert result.reasons == (ReasonCode.SENTINEL_BLOCKED,)


@pytest.mark.parametrize("output", ["record", "frame"])
def test_polars_keeps_invalid_values_in_diagnostic_shapes(
    countries: Resolver, output: str
) -> None:
    pl = pytest.importorskip("polars")
    values = pl.Series(values=[True, "France"], dtype=pl.Object)
    result = countries.bulk(values=values, to="iso3", output=output, on_error="keep")
    rows = result.values.to_list() if output == "record" else result.values.to_dicts()
    assert rows[0]["value"] is True
    assert rows[0]["status"] == "error"
    assert rows[1]["value"] == "FRA"


def test_nullable_pandas_context_matches_null_context(countries: Resolver) -> None:
    pd = pytest.importorskip("pandas")
    result = countries.bulk(
        values=["France", "Canada"],
        context={"country": pd.Series([pd.NA, "None"], dtype="string")},
        on_error="null",
    )
    assert result.source[0].entity_id == "country/FRA"
    assert result.source[1].status is ResolutionStatus.ERROR
