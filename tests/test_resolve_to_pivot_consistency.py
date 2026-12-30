"""The ``to=`` pivot gives one value from resolve(), entity.to(), and bulk()."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from resolvekit._core.api.bulk import _bulk_dispatch
from resolvekit._core.api.resolver import Resolver
from resolvekit._core.model.entity import CodeRecord, EntityRecord
from resolvekit._core.model.entity_attributes import dispatch_pivot
from resolvekit._core.model.result import ReasonCode, ResolutionResult, ResolutionStatus


def _make_entity(iso3: str = "USA", iso2: str = "US") -> EntityRecord:
    return EntityRecord(
        entity_id="country/USA",
        entity_type="geo.country",
        canonical_name="United States",
        canonical_name_norm="united states",
        codes=[
            CodeRecord(system="iso3", value=iso3, value_norm=iso3.lower()),
            CodeRecord(system="iso2", value=iso2, value_norm=iso2.lower()),
        ],
    )


def _resolved(entity: EntityRecord) -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.RESOLVED,
        entity_id=entity.entity_id,
        entity=entity,
        reasons=[ReasonCode.EXACT_NAME_MATCH],
    )


def test_dispatch_pivot_unique_call_site() -> None:
    entity = _make_entity()
    result = dispatch_pivot(entity, "iso3")
    assert result == "USA"


def test_entity_to_method_uses_dispatch_pivot() -> None:
    entity = _make_entity()
    with patch(
        "resolvekit._core.model.entity_attributes.dispatch_pivot",
        wraps=dispatch_pivot,
    ) as mock_dp:
        value = entity.to("iso3")
        mock_dp.assert_called_once_with(entity, "iso3")
    assert value == "USA"


def test_resolve_to_iso3_equals_entity_to_iso3() -> None:
    entity = _make_entity()
    resolved_result = _resolved(entity)

    runner = MagicMock()
    runner.available_packs = frozenset({"geo"})
    resolver = Resolver(runner=runner, cache_size=0)
    resolver._resolve_flow.resolve_row = MagicMock(return_value=resolved_result)

    via_resolve = resolver.resolve("United States", to="iso3")
    via_entity = entity.to("iso3")

    assert via_resolve == via_entity == "USA"


def test_bulk_to_iso3_per_row_equals_resolve_to_iso3() -> None:
    entity = _make_entity()
    resolved_result = _resolved(entity)

    runner = MagicMock()
    runner.available_packs = frozenset({"geo"})
    resolver = Resolver(runner=runner, cache_size=0)
    resolver._resolve_flow.resolve_row = MagicMock(return_value=resolved_result)

    via_resolve = resolver.resolve("United States", to="iso3")

    bulk_result = _bulk_dispatch(
        resolver=resolver,
        values=["United States"],
        to="iso3",
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    assert isinstance(bulk_result, list)
    assert bulk_result[0] == via_resolve == "USA"


def test_dispatch_pivot_known_pivots_all_route() -> None:
    from resolvekit._core.model.entity_attributes import KNOWN_PIVOTS

    entity = _make_entity()
    for target in KNOWN_PIVOTS:
        # May return None if the attribute is not set, but must not raise
        dispatch_pivot(entity, target)


def test_dispatch_pivot_unknown_target_raises() -> None:
    from resolvekit._core.errors import UnknownCodeSystemError

    entity = _make_entity()
    with pytest.raises(UnknownCodeSystemError):
        dispatch_pivot(entity, "nonexistent_system_xyz")
