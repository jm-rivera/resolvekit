from datetime import date
from itertools import combinations, permutations
from pathlib import Path

import pytest

from resolvekit import Resolver
from resolvekit.core.engine import CandidateSource, Constraint, PipelineRunner
from resolvekit.core.engine._stages import retrieval_scope
from resolvekit.core.engine.multi_runner import MultiPackRunner
from resolvekit.core.model import (
    CandidateEvidence,
    CandidateSummary,
    EntityRecord,
    MatchTier,
    NormalizedText,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.core.store import EntityStore
from resolvekit.core.util.normalization import NormalizationProfile, TextNormalizer
from resolvekit.packs.geo import GeoPack
from resolvekit.packs.geo.sources.exact_name import GeoExactNameSource
from resolvekit.packs.geo.sources.symspell import GeoSymSpellSource
from resolvekit.packs.org import OrgPack
from resolvekit.specs import Column


class ScopedStore(EntityStore):
    def __init__(self):
        rows = [
            (f"country/{i:02}", "geo.country", date(1990, 1, 1)) for i in range(50)
        ] + [("region/eligible", "geo.subregion", None)]
        self.records = {
            entity_id: EntityRecord(
                entity_id=entity_id,
                entity_type=entity_type,
                canonical_name="Test place",
                canonical_name_norm="test place",
                valid_until=valid_until,
            )
            for entity_id, entity_type, valid_until in rows
        }

    def get_entity(self, entity_id):
        return self.records.get(entity_id)

    def bulk_get_entities(self, entity_ids):
        return {
            entity_id: self.records[entity_id]
            for entity_id in entity_ids
            if entity_id in self.records
        }

    def lookup_code(self, system, value_norm):
        return []

    def lookup_name_exact(self, value_norm, name_kinds=None):
        if value_norm == "test place" and (not name_kinds or "canonical" in name_kinds):
            return list(self.records)
        return []

    def search_fulltext(self, query_norm, fields=None, limit=10):
        return []

    def get_relations(self, entity_id, relation_type):
        if entity_id == "region/eligible" and relation_type == "contained_in":
            return ["region/parent"]
        return []


@pytest.mark.parametrize(
    "context",
    [
        ResolutionContext(entity_types={"geo.subregion"}),
        ResolutionContext(as_of=date(2000, 1, 1)),
        ResolutionContext(parent_ids=["region/parent"]),
    ],
)
def test_exact_name_budget_counts_eligible_owners(context):
    pack = GeoPack()
    runner = PipelineRunner(
        store=ScopedStore(),
        sources=[source for source in pack.sources if source.name == "geo_exact_name"],
        constraints=pack.constraints,
        feature_extractor=pack.feature_extractor,
        scorer=pack.scorer,
        decision_policy=pack.decision_policy,
        config=pack.config,
        pack_id="geo",
    )
    query = Query(
        raw_text="Test place",
        normalized=NormalizedText(original="Test place", normalized="test place"),
    )
    assert runner.resolve(query, context).entity_id == "region/eligible"


def test_exact_owner_overflow_remains_incomplete():
    pack = GeoPack()
    runner = PipelineRunner(
        store=ScopedStore(),
        sources=[source for source in pack.sources if source.name == "geo_exact_name"],
        constraints=pack.constraints,
        config=pack.config,
        decision_policy=pack.decision_policy,
        pack_id="geo",
        budget=20,
    )
    query = Query(
        raw_text="Test place",
        normalized=NormalizedText(original="Test place", normalized="test place"),
    )
    result = runner.resolve(query, ResolutionContext())
    assert result.status == ResolutionStatus.AMBIGUOUS
    assert ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons


class SpringfieldStore(ScopedStore):
    """Cities sharing one name, with optional prominence and one Spanish owner."""

    def __init__(self, prominences, spanish=None):
        self.spanish = spanish
        self.records = {
            f"geoId/{i:03}": EntityRecord(
                entity_id=f"geoId/{i:03}",
                entity_type="geo.city",
                canonical_name="Springfield",
                canonical_name_norm="springfield",
                attributes={"prominence": prominence},
            )
            for i, prominence in enumerate(prominences)
        }

    def lookup_code(self, system, value_norm):
        return ["country/ESP"] if value_norm == "es" else []

    def lookup_name_exact(self, value_norm, name_kinds=None):
        return list(self.records) if value_norm == "springfield" else []

    def get_relations(self, entity_id, relation_type):
        return ["country/ESP" if entity_id == self.spanish else "country/USA"]


def _geo_runner(store, sources, budget=20):
    pack = GeoPack()
    return PipelineRunner(
        store=store,
        sources=sources,
        constraints=pack.constraints,
        feature_extractor=pack.feature_extractor,
        scorer=pack.scorer,
        decision_policy=pack.decision_policy,
        config=pack.config,
        pack_id="geo",
        budget=budget,
    )


def _geo_query(text):
    return Query(
        raw_text=text,
        normalized=NormalizedText(original=text, normalized=text.lower()),
    )


@pytest.mark.parametrize(
    ("prominences", "expected"),
    [
        ([0.1] * 24 + [0.95], "geoId/024"),
        ([0.1] * 23 + [0.95, 0.95], None),
        ([0.95] * 25, None),
    ],
    ids=["clear-leader", "two-tied-leaders", "all-tied"],
)
def test_exact_owner_overflow_resolves_only_a_clear_leader(prominences, expected):
    runner = _geo_runner(SpringfieldStore(prominences), [GeoExactNameSource()])
    result = runner.resolve(_geo_query("Springfield"), ResolutionContext())
    assert result.entity_id == expected
    assert result.is_ambiguous == (expected is None)


@pytest.mark.parametrize("owners", [15, 60])
def test_scoped_typo_resolves_among_many_foreign_owners(tmp_path, owners):
    dictionary = tmp_path / "symspell.dict"
    dictionary.write_text("springfield 10\n")
    store = SpringfieldStore([0.5] * owners, spanish=f"geoId/{owners - 1:03}")
    runner = _geo_runner(store, [GeoSymSpellSource(dictionary_path=str(dictionary))])
    result = runner.resolve(_geo_query("Springfeld"), ResolutionContext(country="ES"))
    assert result.entity_id == store.spanish


@pytest.mark.parametrize(
    ("prominences", "expected"),
    [([0.1] * 24 + [0.95], "geoId/024"), ([0.95] * 25, None)],
    ids=["clear-leader", "all-tied"],
)
def test_typo_overflow_resolves_only_a_clear_leader(tmp_path, prominences, expected):
    dictionary = tmp_path / "symspell.dict"
    dictionary.write_text("springfield 10\n")
    store = SpringfieldStore(prominences)
    runner = _geo_runner(store, [GeoSymSpellSource(dictionary_path=str(dictionary))])
    result = runner.resolve(_geo_query("Springfeld"), ResolutionContext())
    assert result.entity_id == expected
    if expected is None:
        assert result.reasons == (ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE,)


def test_geo_scope_is_used_for_stop_conditions_and_recovery():
    directory = Path(__file__).parents[2] / "src/resolvekit/_data/geo"
    with Resolver.from_datapacks(
        datapack_paths=[
            directory / name for name in ("countries", "regions", "continents")
        ],
        warm=False,
    ) as resolver:
        match = resolver.resolve(
            "Australia", context={"entity_types": ["geo.subregion"]}, as_result=True
        )
        assert match.entity_id == "m49/053"
        miss = resolver.resolve("Frnace", context={"country": "DE"}, as_result=True)
        assert miss.status == ResolutionStatus.NO_MATCH
        assert not miss.candidates
        assert not miss.refinement_hints


def _contender(pack_id, tier, confidence, *, ambiguous=False):
    candidates = (
        CandidateSummary(
            pack_id=pack_id, entity_id="shared", confidence=confidence, match_tier=tier
        ),
    )
    if ambiguous:
        candidates += (
            CandidateSummary(
                pack_id=pack_id,
                entity_id="alternate",
                confidence=confidence - 0.01,
                match_tier=tier,
            ),
        )
    return ResolutionResult(
        pack_id=pack_id,
        status=ResolutionStatus.AMBIGUOUS if ambiguous else ResolutionStatus.RESOLVED,
        entity_id=None if ambiguous else "shared",
        confidence=None if ambiguous else confidence,
        candidates=candidates,
        match_tier=tier,
    )


def test_weaker_packs_cannot_erase_or_pollute_stronger_local_ambiguity(
    geo_test_datapack,
):
    with Resolver.from_datapacks(datapack_paths=[geo_test_datapack]) as resolver:
        runner = resolver._runner
        assert isinstance(runner, MultiPackRunner)
        exact = _contender("exact", MatchTier.EXACT_NAME, 0.98, ambiguous=True)
        contenders = [
            exact,
            _contender("weak_resolved", MatchTier.FUZZY, 0.70),
            _contender("weaker_resolved", MatchTier.FUZZY, 0.50),
            _contender("weak_ambiguous", MatchTier.FUZZY, 0.99, ambiguous=True),
            _contender("weak_exact", MatchTier.EXACT_NAME, 0.60, ambiguous=True),
        ]
        for size in (1, 2):
            for others in combinations(contenders[1:], size):
                for order in permutations((exact, *others)):
                    result, winner = runner._merge_multiple_results(
                        {item.pack_id: item for item in order}, ResolutionContext()
                    )
                    assert result == exact
                    assert winner == "exact"


def test_explained_uses_actual_pack_query_and_custom_transform(geo_test_datapack):
    class AliasNormalizer(TextNormalizer):
        def normalize(self, text):
            if text == "private-name":
                return "United States"
            if text == "us":
                return "irrelevant"
            return super().normalize(text)

    with Resolver.from_datapacks(
        datapack_paths=[geo_test_datapack], normalizer=AliasNormalizer(), warm=False
    ) as resolver:
        explained = resolver.resolve_explained("private-name")
        assert explained.result.entity_id == "country/USA"
        assert explained.scorecard.query_text == "private-name"
        assert explained.scorecard.normalized_text == "united states"
        assert resolver.resolve_id("us", from_system="iso2") == "country/USA"


def test_scorecard_reports_pack_normalization_and_skips_empty_forms(geo_test_datapack):
    with Resolver.from_datapacks(
        datapack_paths=[geo_test_datapack], warm=False
    ) as resolver:
        explained = resolver.resolve_explained("**United States**")
        assert explained.result.entity_id == "country/USA"
        assert explained.scorecard.normalized_text == "united states"

        resolver.pack_normalizers["geo"] = TextNormalizer(
            NormalizationProfile(strip_punctuation=True)
        )
        no_match = resolver.resolve_explained(".")
        assert no_match.result.status == ResolutionStatus.NO_MATCH
        assert no_match.result.reasons == (ReasonCode.NO_CANDIDATES,)
        assert not no_match.scorecard.normalized_text


def test_evidence_dependent_extension_constraint_runs_once_after_fallback():
    class ExtensionConstraint(Constraint):
        name = "evidence_constraint"

        def __init__(self):
            self.calls = 0

        def apply(self, *, query, context, candidates, store, trace):
            self.calls += 1
            return [
                candidate
                for candidate in candidates
                if candidate.sources[0].source_name == "fallback_exact_name"
            ]

    class FallbackSource(CandidateSource):
        name = "fallback_exact_name"
        reason_code = ReasonCode.EXACT_NAME_MATCH

        def supports(self, domain_pack_id):
            return domain_pack_id == "geo"

        def generate(self, ctx):
            return [
                CandidateEvidence(
                    entity_id="region/eligible",
                    source_name=self.name,
                    raw_score=1.0,
                    match_tier=MatchTier.EXACT_NAME,
                )
            ]

    class ExtensionStore(ScopedStore):
        def lookup_name_exact(self, value_norm, name_kinds=None):
            return ["country/00"] if name_kinds == {"canonical"} else []

    store = ExtensionStore()
    pack = GeoPack()
    constraint = ExtensionConstraint()
    runner = PipelineRunner(
        store=store,
        sources=[source for source in pack.sources if source.name == "geo_exact_name"]
        + [FallbackSource()],
        constraints=[constraint],
        feature_extractor=pack.feature_extractor,
        scorer=pack.scorer,
        config=pack.config,
        decision_policy=pack.decision_policy,
        pack_id="geo",
    )
    query = Query(
        raw_text="Test place",
        normalized=NormalizedText(original="Test place", normalized="test place"),
    )
    assert runner.resolve(query, ResolutionContext()).entity_id == "region/eligible"
    assert constraint.calls == 1


@pytest.mark.parametrize("pack", [GeoPack(), OrgPack()], ids=["geo", "org"])
def test_built_in_constraints_let_sources_stop_early(pack):
    """One undeclared constraint would make every query run all its sources."""
    undeclared = [
        constraint.name
        for constraint in pack.constraints
        if retrieval_scope(constraint, ResolutionContext()) is None
    ]
    assert undeclared == []


@pytest.mark.parametrize("difference", [-0.001, 0.0, 0.001])
def test_competing_ambiguity_can_block_a_higher_tier_single(
    geo_test_datapack, difference
):
    with Resolver.from_datapacks(datapack_paths=[geo_test_datapack]) as resolver:
        runner = resolver._runner
        assert isinstance(runner, MultiPackRunner)
        exact = _contender("exact", MatchTier.EXACT_NAME, 0.85)
        ambiguous = _contender(
            "uncertain", MatchTier.FTS, 0.85 + difference, ambiguous=True
        )
        weak = _contender("weak", MatchTier.FUZZY, 0.5)
        for order in permutations((exact, ambiguous, weak)):
            result, winner = runner._merge_multiple_results(
                {item.pack_id: item for item in order}, ResolutionContext()
            )
            if difference < 0:
                assert result == exact
                assert winner == "exact"
            else:
                assert winner is None
                assert result.is_ambiguous
                assert {c.pack_id for c in result.candidates} == {"exact", "uncertain"}


@pytest.mark.parametrize("difference", [-0.05, -0.001, 0.0])
def test_competing_ambiguity_can_block_a_single_of_the_same_tier(
    geo_test_datapack, difference
):
    with Resolver.from_datapacks(datapack_paths=[geo_test_datapack]) as resolver:
        runner = resolver._runner
        assert isinstance(runner, MultiPackRunner)
        match = _contender("match", MatchTier.FTS, 0.85)
        ambiguous = _contender(
            "uncertain", MatchTier.FTS, 0.85 + difference, ambiguous=True
        )
        for order in permutations((match, ambiguous)):
            result, winner = runner._merge_multiple_results(
                {item.pack_id: item for item in order}, ResolutionContext()
            )
            if difference < 0:
                assert result == match
                assert winner == "match"
            else:
                assert winner is None
                assert result.is_ambiguous


def test_leading_ambiguity_keeps_a_more_confident_match_from_a_weaker_tier(
    geo_test_datapack,
):
    with Resolver.from_datapacks(datapack_paths=[geo_test_datapack]) as resolver:
        runner = resolver._runner
        assert isinstance(runner, MultiPackRunner)
        ambiguous = _contender("uncertain", MatchTier.EXACT_NAME, 0.4, ambiguous=True)
        match = _contender("match", MatchTier.FTS, 0.95)
        rival = _contender("rival", MatchTier.FTS, 0.95, ambiguous=True)
        result, winner = runner._merge_multiple_results(
            {"uncertain": ambiguous, "match": match}, ResolutionContext()
        )
        assert winner is None
        assert {c.pack_id for c in result.candidates} == {"uncertain", "match"}
        # Only a resolved rival earns a place beside a stronger ambiguity.
        result, winner = runner._merge_multiple_results(
            {"uncertain": ambiguous, "rival": rival}, ResolutionContext()
        )
        assert result == ambiguous


@pytest.mark.parametrize(
    ("truncated", "resolves"),
    [
        (MatchTier.FTS, True),
        (MatchTier.EXACT_NAME, False),
        (None, False),
    ],
)
def test_truncated_pack_blocks_only_matches_it_could_overturn(
    geo_test_datapack, truncated, resolves
):
    with Resolver.from_datapacks(datapack_paths=[geo_test_datapack]) as resolver:
        runner = resolver._runner
        assert isinstance(runner, MultiPackRunner)
        exact = _contender("exact", MatchTier.EXACT_NAME, 0.95)
        incomplete = _contender("cut", MatchTier.FTS, 0.6, ambiguous=True).model_copy(
            update={"reasons": (ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE,)}
        )
        incomplete._incomplete_tier = truncated
        result, _ = runner._merge_multiple_results(
            {"exact": exact, "cut": incomplete}, ResolutionContext()
        )
        assert result.is_resolved == resolves
        if not resolves:
            assert ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons


@pytest.mark.parametrize("ambiguous", [False, True])
@pytest.mark.parametrize(
    ("tier", "truncated", "kept"),
    [
        (MatchTier.EXACT_CODE, None, True),
        (MatchTier.EXACT_NAME, None, True),
        (MatchTier.ACRONYM, None, True),
        (MatchTier.FTS, None, False),
        (MatchTier.FUZZY, None, False),
        (MatchTier.FUZZY, MatchTier.FTS, False),
        (MatchTier.FUZZY, MatchTier.EXACT_NAME, True),
    ],
)
def test_code_out_of_scope_admits_only_literal_matches_elsewhere(
    geo_test_datapack, tier, truncated, kept, ambiguous
):
    with Resolver.from_datapacks(datapack_paths=[geo_test_datapack]) as resolver:
        runner = resolver._runner
        assert isinstance(runner, MultiPackRunner)
        code = ResolutionResult(
            pack_id="geo",
            status=ResolutionStatus.NO_MATCH,
            reasons=(ReasonCode.FILTERED_BY_CONSTRAINT,),
        )
        code._code_out_of_scope = True
        other = _contender("custom", tier, 0.95, ambiguous=ambiguous)
        if truncated is not None:
            other = other.model_copy(
                update={"reasons": (ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE,)}
            )
            other._incomplete_tier = truncated
        result, winner = runner._merge_multiple_results(
            {"custom": other, "geo": code}, ResolutionContext()
        )
        assert (result, winner) == ((other, "custom") if kept else (code, "geo"))


def test_exact_match_survives_truncated_fulltext_in_another_pack():
    def records(domain, rows):
        return Resolver.from_records(
            rows,
            domain=domain,
            name="name",
            id="id",
            entity_type=Column("kind"),
            cache=False,
            warm=False,
        )

    companies = [
        {"id": f"o{i:03}", "name": f"San Jose Works {i:03}", "kind": "org.company"}
        for i in range(300)
    ]
    companies.append(
        {"id": "late", "name": "The San Jose Regional Ferry Board", "kind": "org.board"}
    )
    context = ResolutionContext(entity_types={"geo.city", "org.board"})
    with (
        records("geo", [{"id": "sj", "name": "San Jose", "kind": "geo.city"}]) as geo,
        records("org", companies) as org,
        Resolver.from_datapacks(
            datapack_paths=[r._selection.bases[0].load_path for r in (geo, org)],
            routing_mode="hybrid",
            warm=False,
        ) as resolver,
    ):
        runner = resolver._runner
        assert isinstance(runner, MultiPackRunner)
        cut = runner._runners["org"].resolve(_geo_query("San Jose"), context)
        assert ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in cut.reasons
        assert resolver.resolve_id("San Jose", context=context) == "geo/sj"


@pytest.fixture(scope="module")
def bundled():
    with Resolver.auto(warm=False) as resolver:
        yield resolver


@pytest.mark.parametrize(
    ("text", "context", "expected"),
    [
        ("Italian", None, "country/ITA"),
        ("Mexican", None, "country/MEX"),
        ("Brazilian", None, "country/BRA"),
        ("Portuguese", None, "country/PRT"),
        # Geo reads this as an ambiguous region, with less confidence.
        ("East African Community", None, "East_African_Community"),
        # Geo's scoped full-text and fuzzy lookups are cut off for these.
        ("JSF", {"country": "US"}, "org/oecd:agency:915:5"),
        ("AFD", {"country": "US"}, "org/oecd:agency:FRA:3"),
    ],
)
def test_bundled_match_is_not_lost_to_another_pack(bundled, text, context, expected):
    assert bundled.resolve_id(text, context=context) == expected


@pytest.mark.parametrize("code", ["GBR", "DNK", "BHR", "USA"])
def test_country_code_out_of_scope_is_not_matched_to_an_org(bundled, code):
    result = bundled.resolve(code, context={"country": "KE"}, as_result=True)
    assert result.status is ResolutionStatus.NO_MATCH
    assert result.pack_id == "geo"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Not a country code, so the fuzzy match to the org stands.
        ("KFW", "org/oecd:agency:DEU:2"),
        # The code of Australia, and the exact name of an org.
        ("AUS", "org/oecd:agency:909:25"),
    ],
)
def test_org_match_survives_country_scope(bundled, text, expected):
    assert bundled.resolve_id(text, context={"country": "KE"}) == expected
