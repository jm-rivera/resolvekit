"""Explanations retain the inputs and raw decision of the call they describe."""

import csv
import pickle
from pathlib import Path

import pandas as pd
import pytest

from resolvekit import ResolutionContext, Resolver
from resolvekit._core.errors_base import ExplainNotAvailableError
from resolvekit._core.model import (
    MatchTier,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit._core.util.sentinel import SentinelBlocklist
from resolvekit.capabilities import Corrections, Reject


@pytest.fixture(scope="module")
def resolver():
    with Resolver.auto(warm=False) as instance:
        yield instance


def _decision(result):
    return result.status, result.entity_id, tuple(result.reasons)


@pytest.mark.parametrize("text", ["France", "Congo", "Frnace", "Atlantis"])
@pytest.mark.parametrize("include_entity", [False, True])
def test_a_copy_from_json_or_a_pickle_equals_its_result(resolver, text, include_entity):
    result = resolver.resolve(text, include_entity=include_entity)
    read = ResolutionResult.model_validate_json(result.to_json())
    assert result == read == pickle.loads(pickle.dumps(result))
    assert result != read.model_copy(update={"query_text": "other"})
    bare = result.model_copy(update={"candidates": (), "entity": None})
    assert hash(bare) == hash(ResolutionResult.model_validate_json(bare.to_json()))


def test_blocked_query_stays_blocked_when_explained():
    with Resolver.auto(
        warm=False, sentinel_blocklist=SentinelBlocklist(extra={"France"})
    ) as resolver:
        ordinary = resolver.resolve("France")
        assert ordinary.reasons == (ReasonCode.SENTINEL_BLOCKED,)
        assert _decision(ordinary.explain()) == _decision(ordinary)


def test_replay_preserves_constraints_and_snapshots_mutable_context(resolver):
    context = ResolutionContext(parent_ids=["country/COG"])
    result = resolver.resolve("Congo", context=context)
    assert _decision(result) != _decision(resolver.resolve("Congo"))

    context.parent_ids.clear()

    assert _decision(result.explain()) == _decision(result)


def test_explicit_code_explanation_uses_the_recorded_namespace(resolver):
    result = resolver.resolve("NA", from_system="iso2")
    assert result.entity_id == "country/NAM"
    card = result.explain()
    assert _decision(card) == _decision(result)
    assert card.primary_source == "code.iso2"
    assert _decision(resolver.resolve("NA")) != _decision(result)


def test_corrected_and_missing_rows_explain_recorded_outcomes(resolver):
    corrections = Corrections(
        {
            "France": "country/ITA",
            "Ignore this": Reject("a heading"),
            "Missing target": "country/ZZZ",
        },
        strict=False,
    )
    with resolver.variant(
        capabilities=[*resolver.capabilities, corrections]
    ) as corrected:
        result = corrected.bulk(
            values=["France", "Frnace", "Ignore this", None, "Missing target"], to=None
        )
        assert result.source[0].entity_id == "country/ITA"
        assert result.source[1].entity_id == "country/FRA"
        refs = [row._explainer for row in result.source]
        assert refs[0] is not None
        assert all(ref is refs[0] for ref in refs)

        cards = result.explain()
    assert "Corrections" in cards[0].as_text()
    assert "a heading" in cards[2].as_markdown()
    assert all(card is not None for card in cards)
    assert [_decision(card) for card in cards] == [
        _decision(row) for row in result.source
    ]


def test_timeout_explains_the_error_without_replaying(resolver):
    result = resolver.resolve("France", timeout=1e-12)
    assert result.status == ResolutionStatus.ERROR
    assert result.reasons == (ReasonCode.TIMEOUT,)
    card = result.explain()
    assert _decision(card) == _decision(result)
    assert "timeout" in card.as_text()
    assert "timeout" in card.as_markdown()


def test_typo_explanation_reports_the_correction_even_after_promotion(resolver):
    card = resolver.resolve("Frnace").explain()

    assert card.entity_id == "country/FRA"
    assert card.winner is not None
    evidence = " ".join(card.winner.evidence_text).lower()
    assert "correct" in evidence
    assert "france" in evidence
    assert "exactly" not in evidence


@pytest.mark.parametrize(
    ("text", "entity_id"),
    [
        ("Netherlands", "country/NLD"),
        ("Holland", "country/NLD"),
        ("WHO", "org/oecd:provider:928"),
        # The canonical name, stored as an alias, and the reverse.
        ("African Union", "groups/AU"),
        ("Afrique", "wikidataId/Q15"),
    ],
)
def test_explanation_gives_the_name_that_matched(resolver, text, entity_id):
    card = resolver.resolve(text).explain()
    assert card.entity_id == entity_id
    [evidence] = [line for line in card.winner.evidence_text if "name" in line]
    assert f'"{text.lower()}"' in evidence
    assert "canonical" not in evidence


@pytest.mark.parametrize("level", ["minimal", "standard", "full"])
def test_each_verbosity_adds_detail_to_the_same_decision(resolver, level):
    result = resolver.resolve("Holland")
    card = result.explain(verbosity=level)

    assert _decision(card) == _decision(result)
    assert card.score == card.winner.score == result.score
    assert card.primary_source == "geo_exact_name"
    detailed = level != "minimal"
    assert bool(card.winner.sources) is detailed
    assert bool(card.winner.key_features) is detailed
    assert bool(card.winner.evidence_text) is detailed
    assert ("Match Details" in card.as_text()) is detailed
    assert ("Match Details" in card.as_markdown()) is detailed
    assert bool(card.trace_events) is (level == "full")
    assert (card.timing is not None) is (level == "full")

    ambiguous = resolver.resolve("Congo")
    assert bool(ambiguous.explain(verbosity=level).alternatives) is detailed


def test_verbosity_is_accepted_in_any_case(resolver):
    result = resolver.resolve("France")
    assert result.explain(verbosity="FULL").trace_events
    assert result.explain(verbosity="Full").trace_events
    with pytest.raises(ValueError, match=r"minimal.*standard.*full"):
        result.explain(verbosity="verbose")


def test_exact_name_is_not_explained_as_a_correction(resolver):
    # Spelling correction also finds this name, from the text without punctuation.
    result = resolver.resolve("Delta Air Lines, Inc.")
    assert not result.is_spelling_correction
    winner = result.explain().winner
    assert winner is not None
    evidence = winner.evidence_text
    assert any("name" in detail and "exactly" in detail for detail in evidence)
    assert not any("correct" in detail for detail in evidence)


@pytest.mark.parametrize(
    ("text", "tier", "source"),
    [
        ("FRA", MatchTier.EXACT_CODE, "geo_exact_code"),
        ("Cote d'Ivoire", MatchTier.EXACT_NAME, "geo_exact_name"),
        ("Gates Foundation", MatchTier.EXACT_NAME, "org_exact_name"),
        ("Republica de Mocambique", MatchTier.FUZZY, "geo_folded_exact_name"),
        ("Frnace", MatchTier.FUZZY, "geo_symspell_exact_name"),
        ("Bolivia Plurinational", MatchTier.FTS, "geo_fts"),
        ("Volkswagen", MatchTier.FTS, "org_fts"),
        # The company. Its foundation has the name with one more word.
        ("MetLife", MatchTier.FTS, "org_fts"),
        ("Untied Kingdm", MatchTier.FUZZY, "geo_symspell"),
        ("Grmany Fedral", MatchTier.FUZZY, "geo_fuzzy_retrieval"),
        ("Norfnd", MatchTier.FUZZY, "org_symspell"),
    ],
)
def test_primary_source_is_the_one_that_decided_the_match(resolver, text, tier, source):
    # Every candidate also has a fuzzy score, often the highest of its scores.
    result = resolver.resolve(text)
    assert result.match_tier == tier
    assert result.explain().primary_source == source
    [row] = resolver.bulk(values=[text], to=None).explain()
    assert row.primary_source == source


def test_best_projection_stays_ambiguous_in_source_and_review(resolver, tmp_path: Path):
    result = resolver.bulk(values=["Congo"], to=None, on_ambiguous="best")
    assert result.values[0].entity_id in {"country/COG", "country/COD"}
    assert result.source[0].status == ResolutionStatus.AMBIGUOUS
    assert result.source[0].entity_id is None

    review = tmp_path / "review.csv"
    result.to_review(review)
    assert "Congo" in review.read_text()
    assert _decision(result.explain()[0]) == _decision(result.source[0])


def test_every_bulk_shape_sends_a_guess_to_review(resolver, tmp_path: Path):
    values = ["France", "Frnace", "Congo", "Known", "Skipped"]
    known = Corrections({"Known": "country/ITA", "Skipped": Reject()})
    with resolver.variant(capabilities=[*resolver.capabilities, known]) as corrected:
        results = [
            corrected.bulk(values=values, to=None),
            corrected.bulk(values=values, to=None, on_ambiguous="best"),
        ]
    for number, result in enumerate(results):
        review = tmp_path / f"{number}.csv"
        result.to_review(review)
        with review.open(encoding="utf-8-sig", newline="") as fh:
            rows = {row["value"]: row for row in csv.DictReader(fh)}
        assert set(rows) == {"Frnace", "Congo"}
        assert rows["Frnace"]["cand_1_id"] == "country/FRA"
        assert rows["Frnace"]["match_tier"] == "fuzzy"


def test_a_text_is_reviewed_in_the_context_that_left_it_open(resolver, tmp_path):
    types = pd.Series([{"geo.country"}, {"geo.city"}])
    review = tmp_path / "review.csv"
    result = resolver.bulk(values=["France"] * 2, context={"entity_types": types})
    result.to_review(review)
    with review.open(encoding="utf-8-sig", newline="") as fh:
        [row] = csv.DictReader(fh)
    assert (row["value"], row["context.entity_types"]) == ("France", "geo.city")


@pytest.mark.parametrize(
    ("value", "context", "statuses"),
    [
        # A blocklisted text ends before the context is used.
        ("N/A", {"country": pd.Series(["US", "CA"])}, ["no_match", "no_match"]),
        # A failed row asks no question.
        (
            "Congo",
            {"country": pd.Series([None, 17], dtype=object)},
            ["ambiguous", "error"],
        ),
    ],
)
def test_review_export_ignores_rows_that_never_used_their_context(
    tmp_path, value, context, statuses
):
    with Resolver.lite(warm=False) as resolver:
        result = resolver.bulk(
            values=[value, value], context=context, to=None, on_error="null"
        )
    assert [row.status.value for row in result.source] == statuses

    review = tmp_path / "review.csv"
    result.to_review(review)

    with review.open(encoding="utf-8-sig", newline="") as fh:
        assert [row["value"] for row in csv.DictReader(fh)] == [value]


@pytest.mark.parametrize("difference", [{"entity_id": "country/ITA"}, {"score": 0.51}])
def test_explain_rejects_a_contradictory_replay(resolver, monkeypatch, difference):
    result = resolver.resolve("France")
    resolver.diagnostics.cache.clear()
    original = resolver._runner.resolve_detailed

    def resolve_detailed(query, context, **options):
        detailed = original(query, context, **options)
        detailed.result = detailed.result.model_copy(update=difference)
        return detailed

    monkeypatch.setattr(resolver._runner, "resolve_detailed", resolve_detailed)
    with pytest.raises(ExplainNotAvailableError):
        result.explain()
