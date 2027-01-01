"""Tests for the rule that prefers a group in a tie.

All ResolutionResult objects are constructed, so no data pack is opened. The groups
are those of the published lists.
"""

import pytest

from resolvekit._core.api.query.groups import apply_group_preference_tiebreak
from resolvekit._core.api.resolver import Resolver
from resolvekit._core.errors import ResolutionError
from resolvekit._core.model.entity import EntityRecord
from resolvekit._core.model.result import (
    CandidateSummary,
    MatchTier,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._packs.geo.pack import GeoPack
from resolvekit._packs.org.pack import OrgPack


class _StubBackend:
    """Minimal ResolverBackend whose ``resolve()`` returns ``_resolve_result``."""

    def __init__(
        self,
        packs: dict[str, object] | None = None,
        resolve_result: ResolutionResult | None = None,
    ) -> None:
        self._packs = packs or {"geo": GeoPack(), "org": OrgPack()}
        self._resolve_result = resolve_result
        self.available_packs: frozenset[str] = frozenset(self._packs)

    def resolve(
        self, _query: object, _context: object, **_kwargs: object
    ) -> ResolutionResult:  # type: ignore[override]
        if self._resolve_result is not None:
            return self._resolve_result
        raise NotImplementedError("_StubBackend.resolve not configured for this test")

    def resolve_detailed(  # type: ignore[override]
        self, _query: object, _context: object, **_kwargs: object
    ) -> object:
        raise NotImplementedError(
            "_StubBackend.resolve_detailed not used in these tests"
        )

    def close(self) -> None:
        pass

    def get_entity(self, _entity_id: str) -> EntityRecord | None:
        return None

    def store_for_domain(self, _domain: str) -> "_StubBackend":
        return self

    def lookup_code(
        self,
        _system: str,
        _value_norm: str,
        *,
        pack_filter: "frozenset[str] | None" = None,
    ) -> list[str]:
        return []

    @property
    def available_entity_types(self) -> frozenset[str]:
        types: set[str] = set()
        for pack in self._packs.values():
            hints = getattr(pack, "routing_hints", None)
            if hints is not None:
                types.update(getattr(hints, "type_prefixes", frozenset()))
        return frozenset(types)

    @property
    def available_code_systems(self) -> frozenset[str]:
        return frozenset()

    def get_reverse_relations(
        self,
        *,
        entity_id: str,
        relation_type: str,
        as_of: "object | None" = None,
    ) -> list[str]:
        return []

    def get_relations_as_of(
        self,
        *,
        entity_id: str,
        relation_type: str,
        as_of: object,
    ) -> frozenset[str]:
        return frozenset()

    def list_entities_by_type(self, *, entity_type: str) -> list[EntityRecord]:
        return []

    def lookup_pack_id(self) -> "str | None":
        return None

    def lookup_name_exact(
        self,
        *,
        value: str,
        pack_filter: "frozenset[str] | None" = None,
    ) -> "list[tuple[str, str]]":
        return []


def _ambiguous(candidates: list[CandidateSummary]) -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS,
        reasons=[ReasonCode.AMBIGUOUS_LOW_GAP],
        candidates=candidates,
    )


def _resolved(entity_id: str = "groups/G7") -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.RESOLVED,
        entity_id=entity_id,
        score=0.95,
        reasons=[ReasonCode.EXACT_NAME_MATCH],
    )


def _no_match() -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.NO_MATCH,
        reasons=[ReasonCode.NO_CANDIDATES],
    )


def _error() -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.ERROR,
        reasons=[ReasonCode.STORE_ERROR],
    )


def _group_cand(
    entity_id: str = "groups/G7",
    *,
    score: float = 0.92,
    entity_type: str = "geo.organization",
    pack_id: str = "geo",
) -> CandidateSummary:
    return CandidateSummary(
        entity_id=entity_id,
        score=score,
        entity_type=entity_type,
        pack_id=pack_id,
    )


def _non_group_cand(
    entity_id: str = "region/SomeRegion",
    *,
    score: float = 0.91,
    entity_type: str = "geo.region",
    pack_id: str = "geo",
) -> CandidateSummary:
    return CandidateSummary(
        entity_id=entity_id,
        score=score,
        entity_type=entity_type,
        pack_id=pack_id,
    )


def test_rule_fires_when_unique_group_in_top_two() -> None:
    group = _group_cand(score=0.92)
    other = _non_group_cand(score=0.91)
    result = _ambiguous([group, other])

    out = apply_group_preference_tiebreak(result)

    assert out.is_resolved
    assert out.entity_id == group.entity_id
    assert out.score == group.score
    assert out.reasons == (ReasonCode.GROUP_PREFERENCE_TIEBREAK,)
    assert out.match_tier is None
    assert out.candidates == result.candidates


def test_rule_fires_when_group_at_rank_two() -> None:
    other = _non_group_cand(score=0.93)
    group = _group_cand(score=0.91)
    result = _ambiguous([other, group])

    out = apply_group_preference_tiebreak(result)

    assert out.is_resolved
    assert out.entity_id == group.entity_id
    # The score comes from the group at rank 2.
    assert out.score == group.score
    assert out.reasons == (ReasonCode.GROUP_PREFERENCE_TIEBREAK,)
    assert out.match_tier is None

    corrected = group.model_copy(update={"is_spelling_correction": True})
    out = apply_group_preference_tiebreak(_ambiguous([other, corrected]))
    assert (out.match_tier, out.is_spelling_correction) == (MatchTier.FUZZY, True)

    # "Nanto" is the name of a place, and not a misspelt NATO.
    owner = other.model_copy(update={"match_tier": MatchTier.EXACT_NAME})
    tie = _ambiguous([owner, corrected])
    assert apply_group_preference_tiebreak(tie) is tie


def test_rule_no_op_when_group_at_rank_three() -> None:
    other1 = _non_group_cand("region/A", score=0.93)
    other2 = _non_group_cand("region/B", score=0.90)
    group = _group_cand(score=0.85)
    result = _ambiguous([other1, other2, group])

    out = apply_group_preference_tiebreak(result)

    assert out.is_ambiguous
    assert out.reasons == result.reasons


def test_rule_no_op_when_two_groups_tied_at_top() -> None:
    group1 = _group_cand("groups/G7", score=0.92, entity_type="geo.organization")
    group2 = _group_cand("groups/G20", score=0.91, entity_type="geo.continental_union")
    result = _ambiguous([group1, group2])

    out = apply_group_preference_tiebreak(result)

    assert out.is_ambiguous


def test_rule_no_op_when_zero_groups() -> None:
    other1 = _non_group_cand("region/A", score=0.93)
    other2 = _non_group_cand("region/B", score=0.91)
    result = _ambiguous([other1, other2])

    out = apply_group_preference_tiebreak(result)

    assert out.is_ambiguous


def test_rule_no_op_when_already_resolved() -> None:
    result = _resolved()
    out = apply_group_preference_tiebreak(result)
    assert out is result


def test_rule_no_op_when_no_match() -> None:
    result = _no_match()
    out = apply_group_preference_tiebreak(result)
    assert out is result


def test_rule_no_op_when_empty_candidates() -> None:
    result = _ambiguous([])
    out = apply_group_preference_tiebreak(result)
    assert out.is_ambiguous


def test_rule_reads_the_published_lists_and_not_the_type() -> None:
    income = _group_cand("groups/WB.IncomeGroup.Low", entity_type="geo.region")
    area = _non_group_cand("undata-geo/G00100600")
    out = apply_group_preference_tiebreak(_ambiguous([area, income]))
    assert out.entity_id == income.entity_id

    # The UN's area for a group is another record, whatever its type.
    listed = _non_group_cand("undata-geo/G00404000", entity_type="geo.organization")
    out = apply_group_preference_tiebreak(_ambiguous([area, listed]))
    assert out.is_ambiguous


def test_a_failed_lookup_raises_resolution_error() -> None:
    """A store failure in ``entity()`` is no missing entity."""
    backend = _StubBackend(resolve_result=_error())
    resolver = Resolver(runner=backend)  # type: ignore[arg-type]

    with pytest.raises(ResolutionError) as exc_info:
        resolver.entity("StoreFailing")

    assert exc_info.value.status == ResolutionStatus.ERROR


def test_rule_no_op_when_single_candidate() -> None:
    single = _group_cand(score=0.92)
    result = _ambiguous([single])

    out = apply_group_preference_tiebreak(result)

    assert out.is_ambiguous
    assert out.reasons == result.reasons
