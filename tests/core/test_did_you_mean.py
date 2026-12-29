"""Tests for DID_YOU_MEAN candidate population.

The unit tests (capped/dedup/drops/zero-edit) use a lightweight mock
source and store so they don't require a full geo DataPack on disk.
The integration smoke-test uses a real geo install if available.
"""

from pathlib import Path

from resolvekit.core.engine.decision import ThresholdDecisionPolicy
from resolvekit.core.engine.interfaces import CandidateSource, Constraint
from resolvekit.core.engine.runner import PipelineRunner
from resolvekit.core.model import (
    CandidateEvidence,
    GenerationContext,
    MatchTier,
    ReasonCode,
    RefinementHint,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.model.entity import EntityRecord
from tests.conftest import MockEntityStore, make_query


def _make_entity(entity_id: str, name: str = "Some Entity") -> EntityRecord:
    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.country",
        canonical_name=name,
        canonical_name_norm=name.lower(),
    )


def _stub_no_match() -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.NO_MATCH,
        reasons=[ReasonCode.NO_CANDIDATES],
    )


class _SpellingSuggestion:
    """Minimal stand-in for symspellpy's SuggestItem."""

    def __init__(self, term: str, distance: int = 1) -> None:
        self.term = term
        self.distance = distance


class _MockSpellSource(CandidateSource):
    """A source that returns no retrieval candidates but exposes spelling_suggestions."""

    tier = MatchTier.FUZZY

    def __init__(self, name: str, suggestions: list[_SpellingSuggestion]) -> None:
        self._name = name
        self._suggestions = suggestions
        self._name_kinds: set[str] | None = None

    @property
    def name(self) -> str:
        return self._name

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        return []

    def spelling_suggestions(self, text: str) -> list[_SpellingSuggestion]:
        return self._suggestions


class TestDidYouMeanCandidatePopulation:
    """_spelling_suggestions builds CandidateSummary entries from suggestions."""

    def test_did_you_mean_capped_at_three(self) -> None:
        entities = {f"country/E{i}": _make_entity(f"country/E{i}") for i in range(5)}
        names = {f"entity {i}": [f"country/E{i}"] for i in range(5)}
        store = MockEntityStore(entities=entities, names=names)
        suggestions = [_SpellingSuggestion(f"entity {i}", distance=1) for i in range(5)]
        source = _MockSpellSource("mock_spell", suggestions)
        runner = PipelineRunner(
            store=store,
            sources=[source],
            decision_policy=ThresholdDecisionPolicy(
                score_threshold=0.8, min_gap=0.1, gap_inclusive=True
            ),
        )

        result_obj = runner._enricher._spelling_suggestions(query_text="entty")

        assert len(result_obj) == 3

    def test_a_source_that_fails_does_not_stop_the_others(self) -> None:
        class FailingSource(_MockSpellSource):
            def spelling_suggestions(self, text: str) -> list[_SpellingSuggestion]:
                raise RuntimeError("lookup failed")

        store = MockEntityStore(
            entities={"country/USA": _make_entity("country/USA", "United States")},
            names={"united states": ["country/USA"]},
        )
        runner = PipelineRunner(
            store=store,
            sources=[
                FailingSource("failing", []),
                _MockSpellSource("working", [_SpellingSuggestion("united states")]),
            ],
            decision_policy=ThresholdDecisionPolicy(
                score_threshold=0.8, min_gap=0.1, gap_inclusive=True
            ),
        )

        candidates = runner._enricher._spelling_suggestions(query_text="untied stats")

        assert [c.entity_id for c in candidates] == ["country/USA"]

    def test_did_you_mean_dedups_by_entity_id(self) -> None:
        store = MockEntityStore(
            entities={"country/USA": _make_entity("country/USA", "United States")},
            names={
                "united states": ["country/USA"],
                "united statez": ["country/USA"],
            },
        )
        suggestions = [
            _SpellingSuggestion("united states", distance=1),
            _SpellingSuggestion("united statez", distance=2),
        ]
        source = _MockSpellSource("mock_spell", suggestions)
        runner = PipelineRunner(
            store=store,
            sources=[source],
            decision_policy=ThresholdDecisionPolicy(
                score_threshold=0.8, min_gap=0.1, gap_inclusive=True
            ),
        )

        candidates = runner._enricher._spelling_suggestions(query_text="untied stats")

        ids = [c.entity_id for c in candidates]
        assert ids.count("country/USA") == 1

    def test_did_you_mean_drops_suggestions_with_no_entity(self) -> None:
        store = MockEntityStore(entities={}, names={})
        suggestions = [_SpellingSuggestion("ghost country", distance=1)]
        source = _MockSpellSource("mock_spell", suggestions)
        runner = PipelineRunner(
            store=store,
            sources=[source],
            decision_policy=ThresholdDecisionPolicy(
                score_threshold=0.8, min_gap=0.1, gap_inclusive=True
            ),
        )

        candidates = runner._enricher._spelling_suggestions(query_text="gost cuntry")

        assert candidates == []

    def test_did_you_mean_skips_zero_edit_suggestion(self) -> None:
        store = MockEntityStore(
            entities={"country/USA": _make_entity("country/USA", "United States")},
            names={
                "untied stats": ["country/USA"],
                "united states": ["country/USA"],
            },
        )
        suggestions = [
            _SpellingSuggestion("untied stats", distance=0),  # zero-edit
            _SpellingSuggestion("united states", distance=1),
        ]
        source = _MockSpellSource("mock_spell", suggestions)
        runner = PipelineRunner(
            store=store,
            sources=[source],
            decision_policy=ThresholdDecisionPolicy(
                score_threshold=0.8, min_gap=0.1, gap_inclusive=True
            ),
        )

        candidates = runner._enricher._spelling_suggestions(query_text="untied stats")

        assert len(candidates) == 1
        assert candidates[0].entity_id == "country/USA"

    def test_finalize_result_populates_candidates_on_did_you_mean(self) -> None:
        store = MockEntityStore(
            entities={"country/USA": _make_entity("country/USA", "United States")},
            names={"united states": ["country/USA"]},
        )
        suggestions = [_SpellingSuggestion("united states", distance=1)]
        source = _MockSpellSource("mock_spell", suggestions)
        runner = PipelineRunner(
            store=store,
            sources=[source],
            decision_policy=ThresholdDecisionPolicy(
                score_threshold=0.8, min_gap=0.1, gap_inclusive=True
            ),
        )

        finalized = runner._enricher.finalize_result(
            result=_stub_no_match(),
            final_candidates=None,
            context=ResolutionContext(),
            query=make_query("untied sttas"),
        )

        assert RefinementHint.DID_YOU_MEAN in finalized.refinement_hints
        assert len(finalized.candidates) >= 1
        assert finalized.candidates[0].entity_id == "country/USA"


class _UndeclaredConstraint(Constraint):
    """Extension constraint that does not declare a retrieval scope."""

    name = "undeclared"

    def apply(self, query, context, candidates, store, trace):
        return candidates


def test_undeclared_constraint_keeps_did_you_mean() -> None:
    store = MockEntityStore(
        entities={"country/USA": _make_entity("country/USA", "United States")},
        names={"united states": ["country/USA"]},
    )
    runner = PipelineRunner(
        store=store,
        sources=[
            _MockSpellSource("mock_spell", [_SpellingSuggestion("united states")])
        ],
        constraints=[_UndeclaredConstraint()],
        decision_policy=ThresholdDecisionPolicy(
            score_threshold=0.8, min_gap=0.1, gap_inclusive=True
        ),
    )

    result = runner.resolve(make_query("untied sttas"), ResolutionContext())

    assert [c.entity_id for c in result.candidates] == ["country/USA"]
    assert RefinementHint.DID_YOU_MEAN in result.refinement_hints


def test_no_match_with_typo_emits_did_you_mean_candidates(
    geo_test_datapack: Path,
) -> None:
    """End-to-end: a typo query on a pack without a SymSpell dictionary.

    The SymSpell source returns no suggestions, so this checks only that resolve
    returns NO_MATCH or RESOLVED. The unit tests above cover suggestions with mock
    sources.
    """

    from resolvekit.core.api import Resolver

    with Resolver.from_datapacks(
        datapack_paths=[geo_test_datapack], domains=["geo"]
    ) as resolver:
        result = resolver.resolve("Untied Stats")
        # With no SymSpell dictionary in the test pack, no DID_YOU_MEAN is emitted.
        assert result.status in {ResolutionStatus.NO_MATCH, ResolutionStatus.RESOLVED}
