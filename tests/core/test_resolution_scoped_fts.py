import pytest

from resolvekit import Resolver
from resolvekit.core.engine import PipelineRunner
from resolvekit.core.engine.suggest_rank import fuzzy_candidates
from resolvekit.core.explain import NullTraceSink
from resolvekit.core.linking import BaseNormalizer
from resolvekit.core.model import (
    GenerationContext,
    NormalizedText,
    Query,
    ReasonCode,
    ResolutionContext,
)
from resolvekit.core.store.merging import MergingCompositeStore, OverlayPolicy
from resolvekit.core.store.sqlite import SQLiteTuning
from resolvekit.packs.custom.pack import GenericPack
from resolvekit.shared.constraints.type_constraint import TypeConstraint
from resolvekit.specs import Column


def _resolver(rows):
    return Resolver.from_records(
        rows,
        name="name",
        id="id",
        entity_type=Column("kind"),
        cache=False,
        warm=False,
        sqlite_tuning=SQLiteTuning(pool_size=1),
    )


def _query(text):
    return Query(
        raw_text=text,
        normalized=NormalizedText(original=text, normalized=text.lower()),
    )


def _resolve_fts(store, text):
    pack = GenericPack()
    runner = PipelineRunner(
        store=store,
        sources=[source for source in pack.sources if source.name == "custom_fts"],
        constraints=[TypeConstraint("type")],
        feature_extractor=pack.feature_extractor,
        scorer=pack.scorer,
        decision_policy=pack.decision_policy,
        pack_id="custom",
        budget=20,
    )
    return runner.resolve(_query(text), ResolutionContext(entity_types={"custom.good"}))


@pytest.mark.parametrize("layers", [False, True])
def test_scoped_fts_checks_eligibility_before_choosing_phrase_or_and(layers):
    wrong = {"id": "wrong", "name": "Amber Trail West", "kind": "custom.bad"}
    winner = {"id": "winner", "name": "Trail Amber East", "kind": "custom.good"}
    base_rows = [{**winner, "name": "Bramble"}] if layers else [wrong, winner]
    with _resolver(base_rows) as resolver:
        base = resolver.store_for("custom")
        if not layers:
            assert _resolve_fts(base, "Amber Trail").entity_id == "custom/winner"
            return
        with _resolver([wrong, winner]) as overlay:
            merged = MergingCompositeStore(
                [base, overlay.store_for("custom")],
                BaseNormalizer(),
                [None, OverlayPolicy(allow_new_entities=False)],
            )
            assert _resolve_fts(merged, "Amber Trail").entity_id == "custom/winner"


@pytest.mark.parametrize("wrong_count", [75, 260])
def test_scoped_fts_finds_deep_match_or_reports_bounded_evidence(wrong_count):
    rows = [
        {"id": f"a{i:03}", "name": "North Apple", "kind": "custom.bad"}
        for i in range(wrong_count)
    ]
    rows.append(
        {
            "id": "winner",
            "name": "Apple Has An Unusually Long Name",
            "kind": "custom.good",
        }
    )
    with _resolver(rows) as resolver:
        result = _resolve_fts(resolver.store_for("custom"), "Apple")
        if wrong_count < 256:
            assert result.entity_id == "custom/winner"
        else:
            assert result.is_ambiguous
            assert ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons


@pytest.mark.parametrize("wrong_count", [75, 501])
def test_fuzzy_window_is_scoped_before_candidate_limit(wrong_count):
    with _resolver(
        [{"id": "winner", "name": "Amber Tral", "kind": "custom.good"}]
    ) as resolver:
        scope = GenerationContext(
            query=_query("Amber Trail"),
            context=ResolutionContext(entity_types={"custom.good"}),
            store=resolver.store_for("custom"),
            budget=20,
            trace=NullTraceSink(),
            _retain_eligible=lambda ids: [eid for eid in ids if eid == "custom/winner"],
        )
        names = [
            ("amber trail", f"custom/wrong{i}", "canonical", True, "Amber Trail")
            for i in range(wrong_count)
        ] + [("amber tral", "custom/winner", "canonical", True, "Amber Tral")]
        results = fuzzy_candidates("amber trail", names, top_k=10, scope=scope)
        if wrong_count < 500:
            assert [hit.entity_id for hit in results] == ["custom/winner"]
            assert not scope.incomplete
        else:
            assert not results
            assert scope.incomplete
