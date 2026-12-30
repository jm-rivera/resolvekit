import pytest

from resolvekit import Resolver
from resolvekit._core.engine.suggest_rank import fuzzy_candidates
from resolvekit._core.explain import NullTraceSink
from resolvekit._core.linking import BaseNormalizer
from resolvekit._core.model import (
    GenerationContext,
    NormalizedText,
    Query,
    ReasonCode,
    ResolutionContext,
)
from resolvekit._core.store.merging import MergingCompositeStore, OverlayPolicy
from resolvekit._core.store.sqlite import SQLiteTuning
from resolvekit._packs.custom.pack import GenericPack
from resolvekit._shared.constraints.type_constraint import TypeConstraint
from resolvekit.specs import Column
from tests.conftest import single_pack_runner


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
    return _resolve_scoped(store, text, sources=("custom_fts",))


def _resolve_scoped(store, text, sources=None):
    pack = GenericPack()
    runner = single_pack_runner(
        store=store,
        sources=[
            source
            for source in pack.sources
            if sources is None or source.name in sources
        ],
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
        base = resolver._runner.store_for_domain("custom")
        if not layers:
            assert _resolve_fts(base, "Amber Trail").entity_id == "custom/winner"
            return
        with _resolver([wrong, winner]) as overlay:
            merged = MergingCompositeStore(
                [base, overlay._runner.store_for_domain("custom")],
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
        result = _resolve_fts(resolver._runner.store_for_domain("custom"), "Apple")
        if wrong_count < 256:
            assert result.entity_id == "custom/winner"
        else:
            assert result.is_ambiguous
            assert ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons


def test_truncated_fulltext_does_not_override_an_exact_name():
    rows = [
        {"id": f"a{i:03}", "name": f"San Jose District {i:03}", "kind": "custom.bad"}
        for i in range(300)
    ]
    rows.append({"id": "winner", "name": "San Jose", "kind": "custom.good"})
    rows.append({"id": "late", "name": "San Jose Harbour Port", "kind": "custom.good"})
    with _resolver(rows) as resolver:
        store = resolver._runner.store_for_domain("custom")
        assert not store._search_fulltext_in_scope(
            "san jose", 20, lambda ids: [i for i in ids if i == "custom/winner"]
        )[1]
        pack = GenericPack()
        runner = single_pack_runner(
            store=store,
            sources=pack.sources,
            constraints=[TypeConstraint("type")],
            feature_extractor=pack.feature_extractor,
            scorer=pack.scorer,
            decision_policy=pack.decision_policy,
            pack_id="custom",
            budget=20,
        )
        result = runner.resolve(
            _query("San Jose"), ResolutionContext(entity_types={"custom.good"})
        )
    assert result.entity_id == "custom/winner"


def test_scoped_fulltext_keeps_an_augmented_entity():
    base = Resolver.from_records(
        [
            {"id": f"b{i:02}", "name": f"Apple Growers Port {i:02} District", "c": i}
            for i in range(60)
        ],
        domain="geo",
        name="name",
        id="id",
        entity_type="geo.city",
        codes=["c"],
        cache=False,
        warm=False,
    )
    with (
        base,
        base.augment(
            [{"name": "Apple Growers Port X", "c": 999}],
            link_on=["c"],
            on_miss="mint",
            cache=False,
        ) as resolver,
    ):
        store = resolver._runner.store_for_domain("geo")
        (added,) = store.lookup_name_exact("apple growers port x")
        details = resolver._runner._runners["geo"].resolve_detailed(
            _query("Apple Growers Port"),
            ResolutionContext(entity_types={"geo", "geo.city"}),
        )
    candidate = next(c for c in details.candidates if c.entity_id == added)
    assert "geo_fts" in {evidence.source_name for evidence in candidate.sources}
    assert not details.result.is_resolved


@pytest.mark.parametrize("wrong_count", [75, 501])
def test_fuzzy_window_is_scoped_before_candidate_limit(wrong_count):
    with _resolver(
        [{"id": "winner", "name": "Amber Tral", "kind": "custom.good"}]
    ) as resolver:
        scope = GenerationContext(
            query=_query("Amber Trail"),
            context=ResolutionContext(entity_types={"custom.good"}),
            store=resolver._runner.store_for_domain("custom"),
            budget=20,
            trace=NullTraceSink(),
            _retain_eligible=lambda ids: [eid for eid in ids if eid == "custom/winner"],
        )
        names = [
            ("amber trail", f"custom/wrong{i}", "canonical", "Amber Trail")
            for i in range(wrong_count)
        ] + [("amber tral", "custom/winner", "canonical", "Amber Tral")]
        results = fuzzy_candidates("amber trail", names, top_k=10, scope=scope)
        if wrong_count < 500:
            assert [hit.entity_id for hit in results] == ["custom/winner"]
            assert not scope.incomplete
        else:
            assert not results
            assert scope.incomplete


@pytest.mark.parametrize(
    ("text", "complete"), [("oslo 001 zz 77 xx", False), ("oslo 001 zz 77 xxx", True)]
)
def test_a_text_too_long_for_every_name_is_no_match(text, complete):
    """Names under half its length never count, however many of them it contains."""
    rows = [{"name": f"oslo {i:03}", "kind": "a"} for i in range(501)]
    with Resolver.from_records(rows, name="name", cache=False, warm=False) as resolver:
        result = resolver.resolve(text, context={"attributes": {"kind": "a"}})
    assert (result.reasons == (ReasonCode.NO_CANDIDATES,)) is complete


@pytest.mark.parametrize("wrong_count", [100, 700])
def test_weak_fulltext_match_does_not_win_when_fuzzy_evidence_was_cut(wrong_count):
    rows = [
        {
            "id": f"wrong-{i}",
            "name": f"Harbor Lights Company {i:03}",
            "kind": "custom.bad",
        }
        for i in range(wrong_count)
    ]
    rows += [
        {"id": "right", "name": "Harbor Lights", "kind": "custom.good"},
        {
            "id": "long",
            "name": "The Harbr Lights Memorial Foundation Trust of Northern Example County",
            "kind": "custom.good",
        },
    ]
    with _resolver(rows) as resolver:
        result = _resolve_scoped(
            resolver._runner.store_for_domain("custom"), "Harbr Lights"
        )
    if wrong_count == 100:
        assert result.entity_id == "custom/right"
    else:
        assert result.reasons == (ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE,)
