"""Tests for label candidates in snap() and for errors from _apply_to.

snap() resolves free-text candidates such as 'France' to entity IDs before
filtering. _apply_to raises TypeError for a list ``to=`` and
UnknownCodeSystemError for an unknown code system.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from resolvekit.core.api.search.snap import _apply_to, _snap_dispatch
from resolvekit.core.errors import UnknownCodeSystemError
from resolvekit.core.model.entity import CodeRecord, EntityRecord
from resolvekit.core.model.result import (
    CandidateSummary,
    ResolutionResult,
    ResolutionStatus,
)


def _make_entity(
    entity_id: str = "country/FRA", *, canonical_name: str = "France"
) -> EntityRecord:
    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.country",
        canonical_name=canonical_name,
        canonical_name_norm=canonical_name.lower(),
        codes=[
            CodeRecord(
                system="iso3",
                value=entity_id.split("/")[1],
                value_norm=entity_id.split("/")[1].lower(),
            ),
            CodeRecord(system="iso2", value="FR", value_norm="fr"),
        ],
    )


def _make_resolver(
    search_results: list[CandidateSummary],
    entity: EntityRecord | None = None,
    *,
    resolve_id_map: dict[str, str | None] | None = None,
) -> MagicMock:
    """Build a mock Resolver.

    ``resolve_id_map`` maps label strings to entity IDs (or None for
    unresolvable labels). Strings containing '/' are never passed to
    _resolve_label; they pass through _resolve_candidate_to_id unchanged.
    """
    resolver = MagicMock()
    resolver._search_internal.return_value = search_results
    resolver._runner.get_entity.return_value = entity

    def _resolve_label(text: str) -> ResolutionResult:
        entity_id = (resolve_id_map or {}).get(text)
        return ResolutionResult(
            entity_id=entity_id,
            status=ResolutionStatus.RESOLVED
            if entity_id
            else ResolutionStatus.NO_MATCH,
        )

    resolver._resolve_label.side_effect = _resolve_label
    return resolver


def test_label_candidates_resolve_to_entity_ids():
    search_results = [
        CandidateSummary(entity_id="country/FRA", confidence=0.9),
        CandidateSummary(entity_id="country/ESP", confidence=0.5),
    ]
    resolver = _make_resolver(
        search_results,
        entity=_make_entity("country/FRA"),
        resolve_id_map={"France": "country/FRA", "Spain": "country/ESP"},
    )

    result = _snap_dispatch(
        resolver=resolver,
        query="Frnace",  # typo of France
        candidates=["France", "Spain"],
        max_distance=0.5,
        domain=None,
        context=None,
    )
    assert result == "country/FRA"


def test_label_candidates_unresolvable_label_skipped():
    search_results = [
        CandidateSummary(entity_id="country/FRA", confidence=0.9),
    ]
    resolver = _make_resolver(
        search_results,
        entity=_make_entity("country/FRA"),
        resolve_id_map={"France": "country/FRA", "NotACountry": None},
    )

    result = _snap_dispatch(
        resolver=resolver,
        query="France",
        candidates=["France", "NotACountry"],
        max_distance=0.5,
        domain=None,
        context=None,
    )
    assert result == "country/FRA"


def test_label_candidates_all_unresolvable_returns_none():
    resolver = _make_resolver(
        [],
        resolve_id_map={"NotACountry": None, "AlsoNothing": None},
    )

    result = _snap_dispatch(
        resolver=resolver,
        query="Something",
        candidates=["NotACountry", "AlsoNothing"],
        max_distance=0.5,
        domain=None,
        context=None,
    )
    assert result is None


def test_entity_id_candidates_unchanged():
    search_results = [
        CandidateSummary(entity_id="country/FRA", confidence=0.9),
    ]
    resolver = _make_resolver(
        search_results,
        entity=_make_entity("country/FRA"),
    )

    result = _snap_dispatch(
        resolver=resolver,
        query="France",
        candidates=["country/FRA", "country/ESP"],
        max_distance=0.5,
        domain=None,
        context=None,
    )
    resolver._resolve_label.assert_not_called()
    assert result == "country/FRA"


def test_mixed_candidates_label_and_entity_id():
    search_results = [
        CandidateSummary(entity_id="country/FRA", confidence=0.9),
        CandidateSummary(entity_id="country/ESP", confidence=0.7),
    ]
    resolver = _make_resolver(
        search_results,
        entity=_make_entity("country/FRA"),
        resolve_id_map={"Spain": "country/ESP"},
    )

    result = _snap_dispatch(
        resolver=resolver,
        query="Frnace",
        candidates=["country/FRA", "Spain"],  # one ID, one label
        max_distance=0.5,
        domain=None,
        context=None,
    )
    assert result == "country/FRA"
    resolver._resolve_label.assert_called_once_with("Spain")


def test_label_candidates_with_to_pivot():
    search_results = [
        CandidateSummary(entity_id="country/FRA", confidence=0.9),
    ]
    entity = _make_entity("country/FRA")
    resolver = _make_resolver(
        search_results,
        entity=entity,
        resolve_id_map={"France": "country/FRA", "Spain": "country/ESP"},
    )

    result = _snap_dispatch(
        resolver=resolver,
        query="France",
        candidates=["France", "Spain"],
        max_distance=0.5,
        to="iso3",
        domain=None,
        context=None,
    )
    assert result == "FRA"


def test_apply_to_list_raises_type_error():
    search_results = [
        CandidateSummary(entity_id="country/FRA", confidence=0.9),
    ]
    entity = _make_entity("country/FRA")
    resolver = _make_resolver(search_results, entity=entity)

    with pytest.raises(TypeError, match="to= takes a single target string"):
        _snap_dispatch(
            resolver=resolver,
            query="France",
            candidates=["country/FRA"],
            max_distance=0.5,
            to=["iso3", "name"],
            domain=None,
            context=None,
        )


def test_apply_to_unknown_code_system_raises():
    search_results = [
        CandidateSummary(entity_id="country/FRA", confidence=0.9),
    ]
    entity = _make_entity("country/FRA")
    resolver = _make_resolver(search_results, entity=entity)

    with pytest.raises(UnknownCodeSystemError):
        _snap_dispatch(
            resolver=resolver,
            query="France",
            candidates=["country/FRA"],
            max_distance=0.5,
            to="not_a_real_system",
            domain=None,
            context=None,
        )


def test_apply_to_returns_none_when_entity_missing():
    resolver = _make_resolver([], entity=None)

    result = _apply_to(resolver, "country/FRA", "iso3")
    assert result is None


def test_apply_to_returns_entity_id_when_to_is_none():
    resolver = _make_resolver([])
    result = _apply_to(resolver, "country/FRA", None)
    assert result == "country/FRA"
    resolver._runner.get_entity.assert_not_called()
