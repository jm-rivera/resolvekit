"""Explanations retain the inputs and raw decision of the call they describe."""

from pathlib import Path

import pytest

from resolvekit import Crosswalk, ResolutionContext, Resolver
from resolvekit.core.errors_base import ExplainNotAvailableError
from resolvekit.core.model import ReasonCode, ResolutionStatus
from resolvekit.core.util.sentinel import SentinelBlocklist


@pytest.fixture(scope="module")
def resolver():
    with Resolver.auto(warm=False) as instance:
        yield instance


def _decision(result):
    return result.status, result.entity_id, tuple(result.reasons)


def test_blocked_query_stays_blocked_in_detailed_and_explained():
    with Resolver.auto(
        warm=False, sentinel_blocklist=SentinelBlocklist(extra={"France"})
    ) as resolver:
        ordinary = resolver.resolve("France", as_result=True)
        assert ordinary.reasons == (ReasonCode.SENTINEL_BLOCKED,)
        detailed = resolver.resolve_detailed("France")
        explained = resolver.resolve_explained("France")

        assert _decision(detailed.result) == _decision(ordinary)
        assert _decision(explained.result) == _decision(ordinary)
        assert _decision(explained.scorecard) == _decision(ordinary)
        assert _decision(ordinary.explain()) == _decision(ordinary)


def test_replay_preserves_constraints_and_snapshots_mutable_context(resolver):
    context = ResolutionContext(parent_ids=["country/COG"])
    result = resolver.resolve("Congo", context=context, as_result=True)
    assert _decision(result) != _decision(resolver.resolve("Congo", as_result=True))

    context.parent_ids.clear()

    assert _decision(result.explain()) == _decision(result)


def test_explicit_code_explanation_uses_the_recorded_namespace(resolver):
    result = resolver.resolve("NA", from_system="iso2", as_result=True)
    assert result.entity_id == "country/NAM"
    card = result.explain()
    assert _decision(card) == _decision(result)
    assert card.primary_source == "code.iso2"
    assert _decision(
        resolver.resolve_detailed("NA", from_system="iso2").result
    ) == _decision(result)
    assert _decision(
        resolver.resolve_explained("NA", from_system="iso2").scorecard
    ) == _decision(result)
    assert _decision(resolver.resolve("NA", as_result=True)) != _decision(result)


def test_crosswalk_and_missing_rows_explain_recorded_outcomes(resolver):
    result = resolver.bulk(
        values=["France", "Frnace", "Ignore this", None, "Missing target"],
        to=None,
        crosswalk=Crosswalk.from_dict(
            {
                "France": "country/ITA",
                "Ignore this": None,
                "Missing target": "country/ZZZ",
            },
            strict=False,
        ),
    )
    assert result.source[0].entity_id == "country/ITA"
    assert result.source[1].entity_id == "country/FRA"
    refs = [row._explainer for row in result.source]
    assert refs[0] is not None
    assert all(ref is refs[0] for ref in refs)

    cards = result.explain()
    assert "crosswalk" in cards[0].as_text()
    assert "crosswalk_ignore" in cards[2].as_markdown()
    assert all(card is not None for card in cards)
    assert [_decision(card) for card in cards] == [
        _decision(row) for row in result.source
    ]


def test_timeout_explains_the_error_without_replaying(resolver):
    result = resolver.resolve("France", as_result=True, timeout=1e-12)
    assert result.status == ResolutionStatus.ERROR
    assert result.reasons == (ReasonCode.TIMEOUT,)
    card = result.explain()
    assert _decision(card) == _decision(result)
    assert "timeout" in card.as_text()
    assert "timeout" in card.as_markdown()


def test_typo_explanation_reports_the_correction_even_after_promotion(resolver):
    explained = resolver.resolve_explained("Frnace")

    assert explained.result.entity_id == "country/FRA"
    assert explained.scorecard.winner is not None
    evidence = " ".join(explained.scorecard.winner.evidence_text).lower()
    assert "correct" in evidence
    assert "france" in evidence


def test_best_projection_stays_ambiguous_in_source_and_review(resolver, tmp_path: Path):
    result = resolver.bulk(values=["Congo"], to=None, on_ambiguous="best")
    assert result.values[0].entity_id in {"country/COG", "country/COD"}
    assert result.source[0].status == ResolutionStatus.AMBIGUOUS
    assert result.source[0].entity_id is None

    review = tmp_path / "review.csv"
    result.to_review(review)
    assert "Congo" in review.read_text()
    assert "Congo" not in result.to_crosswalk()
    assert _decision(result.explain()[0]) == _decision(result.source[0])


def test_repeated_text_with_conflicting_contexts_is_not_exported(resolver):
    result = resolver.bulk(
        values=["France", "France"],
        context={"entity_types": [{"geo.country"}, {"geo.city"}]},
        to=None,
    )
    assert [row.status for row in result.source] == [
        ResolutionStatus.RESOLVED,
        ResolutionStatus.NO_MATCH,
    ]
    assert "France" not in result.to_crosswalk()


def test_typed_contexts_with_the_same_id_are_not_exported(resolver):
    result = resolver.bulk(
        values=["France", "France"],
        to=None,
        context={"attributes": [{"flag": True}, {"flag": 1}]},
    )

    assert [row.entity_id for row in result.source] == ["country/FRA"] * 2
    assert "France" not in result.to_crosswalk()


@pytest.mark.parametrize(
    "difference", [{"entity_id": "country/ITA"}, {"confidence": 0.51}]
)
def test_explain_rejects_a_contradictory_replay(resolver, monkeypatch, difference):
    result = resolver.resolve("France", as_result=True)
    resolver.diagnostics.cache.clear()
    original = resolver._runner.resolve_detailed

    def resolve_detailed(query, context, **options):
        detailed = original(query, context, **options)
        detailed.result = detailed.result.model_copy(update=difference)
        return detailed

    monkeypatch.setattr(resolver._runner, "resolve_detailed", resolve_detailed)
    with pytest.raises(ExplainNotAvailableError):
        result.explain()
