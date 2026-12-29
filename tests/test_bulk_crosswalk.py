"""Tests for the crosswalk= short-circuit in bulk()."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from resolvekit.core.api.bulk import _bulk_dispatch
from resolvekit.core.errors import CrosswalkError, ResolutionError
from resolvekit.core.model.bulk_result import BulkResult
from resolvekit.core.model.crosswalk import IGNORE, Crosswalk
from resolvekit.core.model.result import (
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)
from tests.bulk_stub import mock_resolver as _mock_resolver_with_entity


def _make_result(
    status: ResolutionStatus = ResolutionStatus.RESOLVED,
    entity_id: str | None = "country/FRA",
    query_text: str | None = None,
) -> ResolutionResult:
    return ResolutionResult(
        status=status,
        entity_id=entity_id,
        reasons=[ReasonCode.EXACT_NAME_MATCH],
        query_text=query_text,
    )


def _make_entity(entity_id: str = "country/COD", iso3: str = "COD") -> MagicMock:
    from resolvekit.core.model.entity import CodeRecord, EntityRecord

    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.country",
        canonical_name="Congo",
        canonical_name_norm="congo",
        codes=[
            CodeRecord(system="iso3", value=iso3, value_norm=iso3.lower()),
        ],
    )


def _dispatch(resolver: MagicMock, values: list, **kwargs) -> object:
    return _bulk_dispatch(
        resolver=resolver,
        values=values,
        to=kwargs.pop("to", None),
        output=kwargs.pop("output", "series"),
        domain=None,
        context=None,
        from_system=None,
        not_found=kwargs.pop("not_found", "null"),
        on_error="raise",
        on_ambiguous="null",
        **kwargs,
    )


def test_crosswalk_short_circuits_resolution():
    """Values in the crosswalk never reach the row resolver."""

    france = _make_result(entity_id="country/FRA").model_copy(
        update={"entity": _make_entity("country/FRA", "FRA")}
    )
    resolver = _mock_resolver_with_entity(
        {"France": france}, {"country/COD": _make_entity("country/COD", "COD")}
    )

    cw = Crosswalk.from_dict({"Congo": "country/COD"})
    _dispatch(resolver, ["Congo", "France"], to="iso3", crosswalk=cw)

    assert [call.args[0] for call in resolver._resolve_inner.call_args_list] == [
        "France"
    ]


def test_crosswalk_pivots_to_iso3():
    """A crosswalk hit is pivoted and counted as resolved."""
    cod_entity = _make_entity("country/COD", "COD")
    resolver = _mock_resolver_with_entity(
        results_by_text={},
        entities_by_id={"country/COD": cod_entity},
    )

    cw = Crosswalk.from_dict({"Congo": "country/COD"})
    result = _dispatch(resolver, ["Congo"], to="iso3", crosswalk=cw)

    assert isinstance(result, list)
    assert result == ["COD"]


def test_crosswalk_pivots_source_status_is_resolved():
    cod_entity = _make_entity("country/COD", "COD")
    resolver = _mock_resolver_with_entity(
        results_by_text={},
        entities_by_id={"country/COD": cod_entity},
    )

    cw = Crosswalk.from_dict({"Congo": "country/COD"})
    br = _dispatch(resolver, ["Congo"], to=None, crosswalk=cw)

    assert isinstance(br, BulkResult)
    assert br.source[0].status == ResolutionStatus.RESOLVED
    assert br.source[0].entity_id == "country/COD"

    s = br.summary()
    assert s.resolved == 1
    assert s.no_match == 0


def test_crosswalk_ignore_yields_none():
    """IGNORE entry maps to None regardless of to= target."""
    resolver = _mock_resolver_with_entity(results_by_text={}, entities_by_id={})

    cw = Crosswalk.from_dict({"Ruritania": IGNORE})
    result = _dispatch(resolver, ["Ruritania"], to="iso3", crosswalk=cw)

    assert result == [None]


def test_crosswalk_ignore_bypasses_not_found_raise():
    """IGNORE is not a miss, so not_found='raise' does not apply."""
    resolver = _mock_resolver_with_entity(results_by_text={}, entities_by_id={})

    cw = Crosswalk.from_dict({"Ruritania": IGNORE})
    result = _dispatch(
        resolver, ["Ruritania"], to="iso3", crosswalk=cw, not_found="raise"
    )
    assert result == [None]


def test_crosswalk_bypasses_code_detection():
    """A value that looks like a code but is in the crosswalk uses the crosswalk."""
    cod_entity = _make_entity("country/COD", "COD")
    resolver = _mock_resolver_with_entity(
        results_by_text={},
        entities_by_id={"country/COD": cod_entity},
    )
    resolver._resolve_inner.side_effect = AssertionError(
        "crosswalk should bypass row lookup"
    )

    cw = Crosswalk.from_dict({"COD": "country/COD"})
    result = _dispatch(resolver, ["COD"], to=None, crosswalk=cw)

    assert isinstance(result, BulkResult)
    assert result.source[0].status == ResolutionStatus.RESOLVED
    assert result.source[0].entity_id == "country/COD"
    resolver._resolve_inner.assert_not_called()


def test_crosswalk_bypasses_from_system():
    """from_system= plus crosswalk: crosswalk wins for matched values."""
    cod_entity = _make_entity("country/COD", "COD")
    resolver = _mock_resolver_with_entity(
        results_by_text={},
        entities_by_id={"country/COD": cod_entity},
    )
    resolver._resolve_inner.side_effect = AssertionError(
        "crosswalk should bypass row lookup"
    )

    cw = Crosswalk.from_dict({"Congo": "country/COD"})
    # Pass from_system directly to _bulk_dispatch, not through _dispatch wrapper.
    result = _bulk_dispatch(
        resolver=resolver,
        values=["Congo"],
        to=None,
        output="series",
        domain=None,
        context=None,
        from_system="iso3",
        not_found="null",
        on_error="raise",
        on_ambiguous="null",
        crosswalk=cw,
    )

    assert isinstance(result, BulkResult)
    assert result.source[0].entity_id == "country/COD"


def test_crosswalk_absent_value_follows_normal_policy():
    france = _make_result(entity_id="country/FRA").model_copy(
        update={"entity": _make_entity("country/FRA", "FRA")}
    )
    resolver = _mock_resolver_with_entity(
        {"France": france}, {"country/COD": _make_entity("country/COD", "COD")}
    )

    cw = Crosswalk.from_dict({"Congo": "country/COD"})
    result = _dispatch(
        resolver, ["Congo", "France", "Unknown"], to="iso3", crosswalk=cw
    )

    assert result[0] == "COD"  # crosswalk hit
    assert result[1] == "FRA"  # resolved normally
    assert result[2] is None  # no match


def test_crosswalk_unknown_id_strict_raises():
    resolver = _mock_resolver_with_entity(
        results_by_text={},
        entities_by_id={},  # country/ZZZ not found
    )

    cw = Crosswalk.from_dict({"X": "country/ZZZ"})  # strict=True by default
    with pytest.raises(CrosswalkError) as exc_info:
        _dispatch(resolver, ["X"], to="iso3", crosswalk=cw)

    assert "country/ZZZ" in exc_info.value.offenders


def test_crosswalk_unknown_id_nonstrict_null():
    resolver = _mock_resolver_with_entity(
        results_by_text={},
        entities_by_id={},
    )

    cw = Crosswalk.from_dict({"X": "country/ZZZ"}, strict=False)
    result = _dispatch(resolver, ["X"], to="iso3", crosswalk=cw, not_found="null")
    assert result == [None]


def test_crosswalk_unknown_id_nonstrict_raise():
    resolver = _mock_resolver_with_entity(
        results_by_text={},
        entities_by_id={},
    )

    cw = Crosswalk.from_dict({"X": "country/ZZZ"}, strict=False)
    with pytest.raises(ResolutionError):
        _dispatch(resolver, ["X"], to="iso3", crosswalk=cw, not_found="raise")


def test_crosswalk_unknown_id_nonstrict_fill_value():
    resolver = _mock_resolver_with_entity(
        results_by_text={},
        entities_by_id={},
    )

    cw = Crosswalk.from_dict({"X": "country/ZZZ"}, strict=False)
    result = _dispatch(resolver, ["X"], to="iso3", crosswalk=cw, fill_value="MISS")
    assert result == ["MISS"]


def test_crosswalk_entry_not_in_input_ignored():
    fra_entity = _make_entity("country/FRA", "FRA")
    resolver = _mock_resolver_with_entity(
        results_by_text={},
        entities_by_id={"country/FRA": fra_entity, "country/COD": _make_entity()},
    )

    cw = Crosswalk.from_dict({"Congo": "country/COD", "France": "country/FRA"})
    result = _dispatch(resolver, ["France"], to=None, crosswalk=cw)

    assert isinstance(result, BulkResult)
    assert result.source[0].entity_id == "country/FRA"
