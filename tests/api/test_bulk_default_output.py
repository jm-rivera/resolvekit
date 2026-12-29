"""Tests for the bulk path with an output spec.

All tests call ``_bulk_dispatch`` directly and build spec manually to isolate
the bulk path from the wiring of a view.
"""

from __future__ import annotations

import warnings

import pytest

from resolvekit import Resolver
from resolvekit.core.api.bulk import _bulk_dispatch
from resolvekit.core.api.output_spec import OutputSpec, compile_output_spec
from resolvekit.core.errors import OutputMissingError, UnknownCodeSystemError
from resolvekit.core.model.bulk_result import BulkResult
from resolvekit.errors import ResolvekitWarning


@pytest.fixture(scope="module")
def r_geo() -> Resolver:
    """Geo countries and continental unions.

    Module selection is authoritative, so "European Union" resolves only if
    geo.continental_unions is listed.
    """
    return Resolver.from_modules(module_ids=["geo.countries", "geo.continental_unions"])


@pytest.fixture(scope="module")
def r_org() -> Resolver:
    """Resolver over org.companies, which has no ISO codes."""
    return Resolver.from_modules(module_ids=["org.companies"])


def _bulk(
    resolver: Resolver,
    values: list[str],
    *,
    spec: OutputSpec | str,
    on_no_value: str = "null",
) -> object:
    return _bulk_dispatch(
        resolver=resolver,
        values=values,
        to=spec,
        on_no_value=on_no_value,
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )


def test_batch_raise_regression_code_system(r_geo: Resolver) -> None:
    """A resolved entity that lacks the code gives None and the batch goes on.

    ``European Union`` lacks ``wikidata``, and ``France`` has it (Q142).
    """
    spec = compile_output_spec("wikidata", "auto", known_systems=r_geo.code_systems())
    assert spec.chain[0].kind == "code", (
        "wikidata must be kind='code' to exercise the bug"
    )

    result = _bulk(r_geo, ["European Union", "France"], spec=spec)
    assert result == [None, "Q142"], f"Expected [None, 'Q142'], got {result!r}"


def test_explicit_to_typo_raises(r_geo: Resolver) -> None:
    with pytest.raises(UnknownCodeSystemError):
        _bulk(r_geo, ["France"], spec="iso33")


def test_spec_path_returns_native_series(r_geo: Resolver) -> None:
    spec = compile_output_spec("iso3", "auto", known_systems=r_geo.code_systems())
    result = _bulk(r_geo, ["France", "Germany"], spec=spec)
    assert not isinstance(result, BulkResult)
    assert result == ["FRA", "DEU"]


def test_chain_fallthrough_iso3_to_name(r_geo: Resolver) -> None:
    spec = compile_output_spec(
        ["iso3", "name"], "auto", known_systems=r_geo.code_systems()
    )
    result = _bulk(r_geo, ["European Union", "France"], spec=spec)
    # European Union has no iso3, and "name" never misses.
    assert result[1] == "FRA"
    assert result[0] == "European Union"


def test_matches_without_the_output_are_counted(r_org: Resolver) -> None:
    spec = compile_output_spec("iso3", "auto", known_systems=r_org.code_systems())

    with pytest.warns(ResolvekitWarning, match="2 rows"):
        result = _bulk(r_org, ["Microsoft", "Apple"], spec=spec, on_no_value="warn")

    assert result == [None, None]


def test_no_warning_when_name_link_hits(r_geo: Resolver) -> None:
    spec = compile_output_spec(
        ["iso3", "name"], "auto", known_systems=r_geo.code_systems()
    )

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result = _bulk(
            r_geo, ["European Union", "France"], spec=spec, on_no_value="warn"
        )

    user_warnings = [w for w in caught if issubclass(w.category, UserWarning)]
    assert not user_warnings, f"Unexpected UserWarning(s): {user_warnings}"
    # EU takes the name and France has iso3.
    assert result[0] is not None
    assert result[1] == "FRA"


def test_warning_message_uses_full_chain_repr(r_org: Resolver) -> None:
    spec = compile_output_spec(
        ["iso3", "iso2"], "auto", known_systems=r_org.code_systems()
    )

    with pytest.warns(UserWarning, match=r"\['iso3', 'iso2'\]"):
        _bulk(r_org, ["Microsoft"], spec=spec, on_no_value="warn")


def test_on_no_value_raise_aborts_batch(r_geo: Resolver) -> None:
    spec = compile_output_spec("wikidata", "auto", known_systems=r_geo.code_systems())

    # European Union lacks wikidata.
    with pytest.raises(OutputMissingError) as exc_info:
        _bulk(
            r_geo,
            ["European Union", "France"],
            spec=spec,
            on_no_value="raise",
        )

    assert exc_info.value.entity_id == "EuropeanUnion"


def test_on_no_value_raise_with_no_match_rows_does_not_raise(r_geo: Resolver) -> None:
    """``on_no_value='raise'`` ignores NO_MATCH rows, which have no entity."""
    spec = compile_output_spec("iso3", "auto", known_systems=r_geo.code_systems())

    result = _bulk(
        r_geo,
        ["zzz_not_a_place", "France"],
        spec=spec,
        on_no_value="raise",
    )
    assert result[0] is None
    assert result[1] == "FRA"
