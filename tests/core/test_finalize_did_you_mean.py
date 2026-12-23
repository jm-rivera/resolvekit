"""DID_YOU_MEAN candidates and refinement hints share one finalization pass.

Hints are derived once, whether or not spelling suggestions are found.
"""

from unittest.mock import patch

from resolvekit.core.engine.decision import ThresholdDecisionPolicy
from resolvekit.core.engine.interfaces import CandidateSource
from resolvekit.core.engine.runner import PipelineRunner
from resolvekit.core.model import (
    CandidateEvidence,
    GenerationContext,
    ReasonCode,
    RefinementHint,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.model.entity import EntityRecord
from tests.conftest import MockEntityStore, make_query

# ---------------------------------------------------------------------------
# Local stubs (re-declared; not re-exported from test_did_you_mean.py)
# ---------------------------------------------------------------------------


class _SpellingSuggestion:
    """Minimal stand-in for symspellpy's SuggestItem."""

    def __init__(self, term: str, distance: int = 1) -> None:
        self.term = term
        self.distance = distance


class _MockSpellSource(CandidateSource):
    """A CandidateSource that returns no retrieval candidates but exposes
    spelling_suggestions, allowing the test to control whether DID_YOU_MEAN fires.
    """

    def __init__(self, name: str, suggestions: list[_SpellingSuggestion]) -> None:
        self._name = name
        self._suggestions = suggestions
        self._name_kinds: set[str] | None = None

    @property
    def name(self) -> str:
        return self._name

    def supports(self, domain_pack_id: str) -> bool:
        return True

    @property
    def reason_code(self) -> ReasonCode:
        return ReasonCode.FUZZY_MATCH

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        return []

    def spelling_suggestions(self, text: str) -> list[_SpellingSuggestion]:
        return self._suggestions


def _make_entity(entity_id: str, name: str = "Some Entity") -> EntityRecord:
    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.country",
        canonical_name=name,
        canonical_name_norm=name.lower(),
    )


def _no_match_result() -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.NO_MATCH,
        reasons=[ReasonCode.NO_CANDIDATES],
    )


def _runner(store: MockEntityStore, source: CandidateSource) -> PipelineRunner:
    return PipelineRunner(
        store=store,
        sources=[source],
        decision_policy=ThresholdDecisionPolicy(
            confidence_threshold=0.8, min_gap=0.1, gap_inclusive=True
        ),
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestFinalizeRefinementHints:
    """Refinement hints run once per result."""

    def test_did_you_mean_active_suppresses_second_hint_pass(self) -> None:
        """When spelling recovery succeeds, hint derivation runs once.

        Also asserts that DID_YOU_MEAN hint survives in the output and that
        spelling-suggestion candidates are attached to the result.
        """
        store = MockEntityStore(
            entities={"country/USA": _make_entity("country/USA", "United States")},
            names={"united states": ["country/USA"]},
        )
        suggestions = [_SpellingSuggestion("united states", distance=1)]
        source = _MockSpellSource("mock_spell", suggestions)
        enricher = _runner(store, source)._enricher

        with patch.object(
            enricher,
            "_derive_refinement_hints",
            wraps=enricher._derive_refinement_hints,
        ) as derive:
            finalized = enricher.finalize_result(
                result=_no_match_result(),
                final_candidates=None,
                context=ResolutionContext(),
                query=make_query("untied sttas"),
            )

        assert derive.call_count == 1
        assert RefinementHint.DID_YOU_MEAN in finalized.refinement_hints
        assert len(finalized.candidates) >= 1
        assert finalized.candidates[0].entity_id == "country/USA"

    def test_no_suggestions_runs_one_hint_pass(self) -> None:
        """When recovery finds no suggestions, hint derivation still runs once."""
        store = MockEntityStore(entities={}, names={})
        source = _MockSpellSource("mock_spell", suggestions=[])
        enricher = _runner(store, source)._enricher

        with patch.object(
            enricher,
            "_derive_refinement_hints",
            wraps=enricher._derive_refinement_hints,
        ) as derive:
            enricher.finalize_result(
                result=_no_match_result(),
                final_candidates=None,
                context=ResolutionContext(),
                query=make_query("gost cuntry"),
            )

        assert derive.call_count == 1
