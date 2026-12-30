"""Tests for span detection and cross-pack arbitration.

Covers leftmost-longest matching, overlapping-span arbitration by score
and domain priority, NIL vs RESOLVED resolution, and non-overlapping span survival.
"""

from __future__ import annotations

from itertools import permutations

import pytest

from resolvekit._core.model.result import ResolutionResult, ResolutionStatus
from resolvekit._core.parse.automaton import PackAutomaton
from resolvekit._core.parse.detect import _LinkedSpan, arbitrate_cross_pack
from resolvekit._core.registry import pack_type_for
from resolvekit._packs.geo.pack import GEO_NORMALIZATION_PROFILE


@pytest.fixture
def countries_automaton(countries_store) -> PackAutomaton:
    """SMALL geo automaton over the bundled countries data."""
    from resolvekit._packs._places import _SMALL_ENTITY_TYPE_PREFIXES

    return PackAutomaton(
        store=countries_store,
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_prefixes=_SMALL_ENTITY_TYPE_PREFIXES,
    )


def _make_result(
    *,
    status: ResolutionStatus,
    score: float | None = None,
    entity_id: str | None = None,
) -> ResolutionResult:
    """Build a bare ResolutionResult (no _explainer) for unit tests."""
    return ResolutionResult(
        status=status,
        score=score,
        entity_id=entity_id,
    )


def _make_linked(
    *,
    start: int,
    end: int,
    pack_id: str,
    status: ResolutionStatus,
    score: float | None,
    entity_id: str | None = None,
) -> _LinkedSpan:
    result = _make_result(status=status, score=score, entity_id=entity_id)
    return _LinkedSpan(
        start=start,
        end=end,
        surface="text"[start:end] if end <= 4 else "x" * (end - start),
        entity_ids=[],
        pack_id=pack_id,
        result=result,
        status=status,
        score=score,
        entity_id=entity_id,
        entity_type=None,
        tie_rank=pack_type_for(pack_id).parse_policy.tie_rank,
    )


def test_south_sudan_wins_over_sudan(
    countries_automaton: PackAutomaton,
) -> None:
    """Leftmost-longest matching takes 'South Sudan' over 'Sudan'."""
    raw = "The crisis in South Sudan continues"
    hits = countries_automaton.find(raw)
    surfaces = [h.surface.lower() for h in hits]
    assert any("south sudan" in s for s in surfaces), (
        f"'South Sudan' not detected; got: {[h.surface for h in hits]}"
    )
    for hit in hits:
        if hit.surface.lower() == "sudan":
            # "Sudan" is valid only at another offset, and this text has none.
            assert not (
                hit.start >= raw.lower().index("south")
                and hit.end <= raw.lower().index("south") + len("south sudan")
            ), "Bare 'Sudan' must not overlap with 'South Sudan' hit"


def test_arbitration_geo_high_conf_beats_org_low_conf() -> None:
    geo_span = _make_linked(
        start=0,
        end=5,
        pack_id="geo",
        status=ResolutionStatus.RESOLVED,
        score=0.9,
        entity_id="country/KEN",
    )
    org_span = _make_linked(
        start=0,
        end=5,
        pack_id="org",
        status=ResolutionStatus.RESOLVED,
        score=0.6,
        entity_id="org/KEN",
    )
    result = arbitrate_cross_pack([geo_span, org_span])
    assert len(result) == 1
    assert result[0].pack_id == "geo"
    assert result[0].entity_id == "country/KEN"


def test_arbitration_org_high_conf_beats_geo_low_conf() -> None:
    geo_span = _make_linked(
        start=0,
        end=5,
        pack_id="geo",
        status=ResolutionStatus.RESOLVED,
        score=0.6,
        entity_id="country/KEN",
    )
    org_span = _make_linked(
        start=0,
        end=5,
        pack_id="org",
        status=ResolutionStatus.RESOLVED,
        score=0.9,
        entity_id="org/KEN",
    )
    result = arbitrate_cross_pack([geo_span, org_span])
    assert len(result) == 1
    assert result[0].pack_id == "org"
    assert result[0].entity_id == "org/KEN"


def test_arbitration_equal_conf_geo_priority_wins() -> None:
    geo_span = _make_linked(
        start=0,
        end=5,
        pack_id="geo",
        status=ResolutionStatus.RESOLVED,
        score=0.75,
        entity_id="country/KEN",
    )
    org_span = _make_linked(
        start=0,
        end=5,
        pack_id="org",
        status=ResolutionStatus.RESOLVED,
        score=0.75,
        entity_id="org/KEN",
    )
    result = arbitrate_cross_pack([geo_span, org_span])
    assert len(result) == 1
    assert result[0].pack_id == "geo", "geo must win tie-break by domain priority"


def test_arbitration_stored_name_beats_a_more_confident_correction() -> None:
    corrected = _make_linked(
        start=0,
        end=5,
        pack_id="geo",
        status=ResolutionStatus.RESOLVED,
        score=0.95,
        entity_id="country/KEN",
    )._replace(is_spelling_correction=True)
    stored = _make_linked(
        start=0,
        end=9,
        pack_id="org",
        status=ResolutionStatus.RESOLVED,
        score=0.75,
        entity_id="org/KEN",
    )
    assert arbitrate_cross_pack([corrected, stored]) == [stored]
    assert arbitrate_cross_pack([stored, corrected]) == [stored]

    # "Russie" in "Federation de Russie" is only part of the corrected name.
    part = stored._replace(start=2, end=5)
    assert arbitrate_cross_pack([corrected, part]) == [corrected]

    # A correction that loses one overlap displaces no other stored name.
    first = stored._replace(start=0, end=2)
    better = stored._replace(start=3, end=5, score=0.99)
    assert arbitrate_cross_pack([corrected, first, better]) == [first, better]


def test_arbitration_nil_vs_resolved_resolved_wins() -> None:
    """A RESOLVED span beats a NIL (NO_MATCH) span regardless of score."""
    nil_span = _make_linked(
        start=0,
        end=5,
        pack_id="geo",
        status=ResolutionStatus.NO_MATCH,
        score=0.99,  # high near-miss score
        entity_id=None,
    )
    resolved_span = _make_linked(
        start=0,
        end=5,
        pack_id="org",
        status=ResolutionStatus.RESOLVED,
        score=0.55,  # lower, but RESOLVED
        entity_id="org/UN",
    )
    result = arbitrate_cross_pack([nil_span, resolved_span])
    assert len(result) == 1
    assert result[0].status == ResolutionStatus.RESOLVED
    assert result[0].entity_id == "org/UN"


def test_arbitration_both_nil_geo_wins() -> None:
    geo_nil = _make_linked(
        start=0,
        end=5,
        pack_id="geo",
        status=ResolutionStatus.NO_MATCH,
        score=0.4,
    )
    org_nil = _make_linked(
        start=0,
        end=5,
        pack_id="org",
        status=ResolutionStatus.NO_MATCH,
        score=0.4,
    )
    result = arbitrate_cross_pack([geo_nil, org_nil])
    assert len(result) == 1
    assert result[0].pack_id == "geo"


def test_adjacent_spans_both_survive() -> None:
    # [0, 5) and [5, 10) are adjacent, not overlapping.
    geo_span = _make_linked(
        start=0,
        end=5,
        pack_id="geo",
        status=ResolutionStatus.RESOLVED,
        score=0.9,
        entity_id="country/KEN",
    )
    org_span = _make_linked(
        start=5,
        end=10,
        pack_id="org",
        status=ResolutionStatus.RESOLVED,
        score=0.9,
        entity_id="org/UN",
    )
    result = arbitrate_cross_pack([geo_span, org_span])
    assert len(result) == 2
    assert {s.entity_id for s in result} == {"country/KEN", "org/UN"}


def test_non_overlapping_same_pack_both_survive() -> None:
    span_a = _make_linked(
        start=0,
        end=5,
        pack_id="geo",
        status=ResolutionStatus.RESOLVED,
        score=0.9,
        entity_id="country/KEN",
    )
    span_b = _make_linked(
        start=10,
        end=15,
        pack_id="geo",
        status=ResolutionStatus.RESOLVED,
        score=0.8,
        entity_id="country/SOM",
    )
    result = arbitrate_cross_pack([span_a, span_b])
    assert len(result) == 2


def test_three_span_cluster_resolves_correctly() -> None:
    # All three overlap at [0, 10).
    geo_a = _make_linked(
        start=0,
        end=10,
        pack_id="geo",
        status=ResolutionStatus.RESOLVED,
        score=0.6,
        entity_id="country/A",
    )
    org_b = _make_linked(
        start=2,
        end=8,
        pack_id="org",
        status=ResolutionStatus.RESOLVED,
        score=0.85,
        entity_id="org/B",
    )
    result = arbitrate_cross_pack([geo_a, org_b])
    assert len(result) == 1
    assert result[0].entity_id == "country/A"

    # Neither name holds the other, so the one with the higher score stays.
    result = arbitrate_cross_pack([geo_a._replace(end=6), org_b])
    assert [span.entity_id for span in result] == ["org/B"]

    # "Kenya" stays when "Kenya Water Fund for South" loses to "South Sudan".
    inside = org_b._replace(start=0, end=3, pack_id="custom", entity_id="in")
    after = org_b._replace(start=8, end=14, entity_id="after")
    result = arbitrate_cross_pack([geo_a, inside, after])
    assert [span.entity_id for span in result] == ["in", "after"]

    # Each of these beats one of the others. Their order does not matter.
    longest = geo_a._replace(start=4, end=20, pack_id="custom", entity_id="longest")
    short = org_b._replace(start=4, end=9, score=0.9, entity_id="short")
    before = geo_a._replace(end=6, score=0.7, entity_id="before")
    for spans in permutations([longest, short, before]):
        result = arbitrate_cross_pack(list(spans))
        assert [span.entity_id for span in result] == ["short"]
