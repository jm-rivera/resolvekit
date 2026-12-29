"""Tests for the AmbiguousResolutionError hint and message.

The error holds no resolver, so its hint names the method that checks a filter.
``str(e)`` previews the top candidates and refers to ``.candidates``.
"""

from __future__ import annotations

from resolvekit.core.errors import AmbiguousResolutionError
from resolvekit.core.model import CandidateSummary


def _cand(entity_id: str, entity_type: str, score: float) -> CandidateSummary:
    return CandidateSummary(entity_id=entity_id, entity_type=entity_type, score=score)


class TestAmbiguousResolutionErrorHint:
    def test_hint_does_not_guess_a_filter(self) -> None:
        candidates = [
            _cand("city/X", "geo.city", 0.90),
            _cand("admin1/Y", "geo.admin1", 0.89),
        ]
        err = AmbiguousResolutionError(candidates=candidates)
        assert err.hint is not None
        assert "refinements()" in err.hint
        assert "entity_types" not in err.hint

    def test_caller_supplied_hint_wins(self) -> None:
        err = AmbiguousResolutionError(candidates=None, hint="custom hint")
        assert err.hint == "custom hint"


class TestAmbiguousResolutionErrorMessage:
    def test_message_previews_candidates_and_references_attribute(self) -> None:
        candidates = [
            _cand("country/COD", "geo.country", 0.922),
            _cand("country/COG", "geo.country", 0.918),
            _cand("wikidataId/Q1", "geo.admin2", 0.876),
            _cand("wikidataId/Q2", "geo.city", 0.873),
        ]
        msg = str(AmbiguousResolutionError(candidates=candidates))
        assert "country/COD" in msg
        assert "0.92" in msg
        assert ".candidates" in msg
        # Preview is capped, so a "..." marker appears for >3 candidates.
        assert "..." in msg

    def test_message_without_candidates_is_bare_count(self) -> None:
        msg = str(AmbiguousResolutionError(candidates=None))
        assert "0 candidates" in msg
