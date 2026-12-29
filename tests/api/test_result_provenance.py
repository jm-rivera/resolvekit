"""Explanations retain the inputs and raw decision of the call they describe."""

import csv
from pathlib import Path

import pytest

from resolvekit import Crosswalk, ResolutionContext, Resolver
from resolvekit.core.errors_base import ExplainNotAvailableError
from resolvekit.core.model import MatchTier, ReasonCode, ResolutionStatus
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
    assert "exactly" not in evidence


@pytest.mark.parametrize(
    ("text", "entity_id"),
    [
        ("Netherlands", "country/NLD"),
        ("Holland", "country/NLD"),
        ("WHO", "org/oecd:agency:928:1"),
        # The canonical name, stored as an alias, and the reverse.
        ("African Union", "groups/AU"),
        ("Afrique", "wikidataId/Q15"),
    ],
)
def test_explanation_gives_the_name_that_matched(resolver, text, entity_id):
    card = resolver.resolve(text, as_result=True).explain()
    assert card.entity_id == entity_id
    [evidence] = [line for line in card.winner.evidence_text if "name" in line]
    assert f'"{text.lower()}"' in evidence
    assert "canonical" not in evidence


@pytest.mark.parametrize("level", ["minimal", "standard", "full"])
def test_each_verbosity_adds_detail_to_the_same_decision(resolver, level):
    result = resolver.resolve("Holland", as_result=True)
    card = result.explain(verbosity=level)

    assert _decision(card) == _decision(result)
    assert card.confidence == card.winner.confidence == result.confidence
    assert card.primary_source == "geo_exact_name"
    detailed = level != "minimal"
    assert bool(card.winner.sources) is detailed
    assert bool(card.winner.key_features) is detailed
    assert bool(card.winner.evidence_text) is detailed
    assert ("Match Details" in card.as_text()) is detailed
    assert ("Match Details" in card.as_markdown()) is detailed
    assert bool(card.trace_events) is (level == "full")
    assert (card.timing is not None) is (level == "full")

    ambiguous = resolver.resolve("Congo", as_result=True)
    assert bool(ambiguous.explain(verbosity=level).alternatives) is detailed


def test_verbosity_is_accepted_in_any_case(resolver):
    result = resolver.resolve("France", as_result=True)
    assert result.explain(verbosity="FULL").trace_events
    assert resolver.resolve_explained("France", verbosity="Full").scorecard.trace_events
    with pytest.raises(ValueError, match=r"minimal.*standard.*full"):
        result.explain(verbosity="verbose")


def test_exact_name_is_not_explained_as_a_correction(resolver):
    # Spelling correction also finds this name, from the text without punctuation.
    explained = resolver.resolve_explained("Delta Air Lines, Inc.")
    assert not explained.result.is_spelling_correction
    assert explained.scorecard.winner is not None
    evidence = explained.scorecard.winner.evidence_text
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
        ("Untied Kingdm", MatchTier.FUZZY, "geo_symspell"),
        ("Grmany Fedral", MatchTier.FUZZY, "geo_fuzzy_retrieval"),
        ("Norfnd", MatchTier.FUZZY, "org_symspell"),
    ],
)
def test_primary_source_is_the_one_that_decided_the_match(resolver, text, tier, source):
    # Every candidate also has a fuzzy score, often the highest of its scores.
    result = resolver.resolve(text, as_result=True)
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
    assert "Congo" not in result.to_crosswalk()
    assert _decision(result.explain()[0]) == _decision(result.source[0])


def test_every_bulk_shape_sends_a_guess_to_review(resolver, tmp_path: Path):
    values = ["France", "Frnace", "Congo", "Known", "Skipped"]
    known = Crosswalk.from_dict({"Known": "country/ITA", "Skipped": None})
    options = {"values": values, "crosswalk": known}
    results = [
        resolver.bulk(to=None, **options),
        resolver.bulk(to=None, on_ambiguous="best", **options),
        resolver.bulk(to="iso3", output="record", **options),
        resolver.to("iso3").bulk(output="frame", on_ambiguous="best", **options),
    ]
    for number, result in enumerate(results):
        review = tmp_path / f"{number}.csv"
        result.to_review(review)
        with review.open(encoding="utf-8", newline="") as fh:
            rows = {row["value"]: row for row in csv.DictReader(fh)}
        assert set(rows) == {"Frnace", "Congo"}
        assert rows["Frnace"]["cand_1_id"] == "country/FRA"
        assert rows["Frnace"]["match_tier"] == "fuzzy"
        with pytest.warns(UserWarning, match="2 distinct"):
            crosswalk = result.to_crosswalk()
        stored = {"France", "Known", "Skipped"}
        assert {value for value in values if value in crosswalk} == stored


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


@pytest.mark.parametrize(
    "context",
    [
        {"as_of": ["2000-01-01", "2020-01-01"]},
        {"country": [None, "FR"]},
        {"attributes": [{}, {"raw_entity_type": "Country"}]},
    ],
)
def test_one_answer_under_different_contexts_is_exported(resolver, context):
    result = resolver.bulk(values=["France", "France"], to=None, context=context)

    assert [row.entity_id for row in result.source] == ["country/FRA"] * 2
    assert result.to_crosswalk()._get("France") == "country/FRA"


@pytest.mark.parametrize(
    ("value", "context", "from_system"),
    [
        # One row has a match and the other has none.
        ("Guinea", {"country": ["PG", "GN"]}, None),
        ("France", {"entity_types": [{"geo.country"}, {"geo.city"}]}, None),
    ],
)
def test_review_export_refuses_conflicted_values_before_opening_file(
    tmp_path, value, context, from_system
):
    with Resolver.lite(warm=False) as resolver:
        result = resolver.bulk(
            values=[value, value],
            context=context,
            to=None,
            from_system=from_system,
            on_error="null",
        )
    review = tmp_path / "review.csv"
    review.write_text("previous file", encoding="utf-8")

    with pytest.raises(ValueError, match="conflicting"):
        result.to_review(review)

    assert review.read_text(encoding="utf-8") == "previous file"


@pytest.mark.parametrize("failure", ["raised", "returned"])
def test_a_failed_row_does_not_block_the_answer_of_another_row(monkeypatch, failure):
    with Resolver.lite(warm=False) as resolver:
        resolve_inner = resolver._resolve_inner
        calls = 0

        def fail_first_row(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls > 1:
                return resolve_inner(*args, **kwargs)
            if failure == "raised":
                raise TimeoutError
            # An expired deadline makes the resolver return a timeout row.
            return resolve_inner(*args, **{**kwargs, "deadline": 0.0})

        monkeypatch.setattr(resolver, "_resolve_inner", fail_first_row)
        result = resolver.bulk(
            values=["France", "France"],
            context={"country": ["US", "FR"]},
            to=None,
            on_error="null",
        )
    assert result.source[0].status is ResolutionStatus.ERROR
    assert result.source[1].entity_id == "country/FRA"

    assert result.to_crosswalk()._get("France") == "country/FRA"


@pytest.mark.parametrize(
    ("value", "context", "statuses"),
    [
        # Blank and blocklisted inputs end before the context is used.
        ("N/A", {"country": ["US", "CA"]}, ["no_match", "no_match"]),
        (" ", {"country": ["US", "CA"]}, ["no_match", "no_match"]),
        # A failed row neither blocks the value nor supplies a decision.
        ("Congo", {"country": [None, 17]}, ["ambiguous", "error"]),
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

    with review.open(encoding="utf-8", newline="") as fh:
        assert [row["value"] for row in csv.DictReader(fh)] == [value]


@pytest.mark.parametrize(
    ("chosen", "strict"), [("country/FRA", True), ("IGNORE", False)]
)
def test_review_import_refuses_conflicted_manual_decision(
    resolver, tmp_path, chosen, strict
):
    result = resolver.bulk(
        values=["France", "France"],
        context={"entity_types": [{"geo.country"}, {"geo.city"}]},
        to=None,
    )
    review = tmp_path / "review.csv"
    review.write_text(f"value,chosen\nFrance,{chosen}\n", encoding="utf-8")

    with pytest.raises(
        ValueError, match=r"Cannot apply review decision for 'France'.*conflicting"
    ):
        result.to_crosswalk(review=review, strict=strict)


def test_review_allows_unrelated_decisions_when_resolved_values_conflict(
    resolver, tmp_path
):
    result = resolver.bulk(
        values=["Congo", "Congo", "Frnace"],
        context={"country": ["CG", "CD", None]},
        to=None,
    )
    assert [row.entity_id for row in result.source[:2]] == [
        "country/COG",
        "country/COD",
    ]
    review = tmp_path / "review.csv"
    result.to_review(review)
    assert "Frnace" in review.read_text(encoding="utf-8")

    review.write_text("value,chosen\nCongo,\nFrnace,country/FRA\n", encoding="utf-8")
    crosswalk = result.to_crosswalk(review=review)
    assert "Congo" not in crosswalk
    assert crosswalk._get("Frnace") == "country/FRA"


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
