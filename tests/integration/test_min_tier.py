"""``min_tier`` and ``prefer_types`` hold on every call that returns a match."""

from collections.abc import Iterator

import pandas as pd
import polars as pl
import pytest

import resolvekit as rk
import resolvekit.pandas
import resolvekit.polars
from resolvekit import (
    IGNORE,
    AmbiguousResolutionError,
    Crosswalk,
    ExplainNotAvailableError,
    Resolver,
)
from resolvekit.core.api.query.match_policy import match_policy_options
from resolvekit.core.model import (
    CandidateSummary,
    MatchTier,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)

TYPO = "Frnace"
FULL_TEXT = "Mali Republic"
PROVIDER = "org.development_finance_provider"


@pytest.fixture(scope="module")
def resolver() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as shared:
        yield shared


@pytest.fixture(scope="module", params=["one domain", "several domains"])
def by_domains(request, resolver) -> Iterator[Resolver]:
    if request.param == "several domains":
        yield resolver
        return
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as countries:
        yield countries


# ----------------------------------------------------------------------
# min_tier: what each tier accepts
# ----------------------------------------------------------------------


@pytest.mark.parametrize("tier", ["exact", "acronym", "fts"])
@pytest.mark.parametrize("text", ["France", "FRA", "Norfund"])
def test_codes_names_and_aliases_meet_every_tier(resolver, text, tier):
    default = resolver.resolve(text, as_result=True)
    assert default.is_resolved
    assert resolver.resolve(text, as_result=True, min_tier=tier) == default


@pytest.mark.parametrize("tier", ["exact", "acronym", "fts"])
@pytest.mark.parametrize(
    ("text", "expected"), [(TYPO, "country/FRA"), ("Turkiye", "country/TUR")]
)
def test_spelling_correction_is_below_every_tier(resolver, tier, text, expected):
    default = resolver.resolve(text, as_result=True)
    assert default.entity_id == expected
    assert default.match_tier is MatchTier.EXACT_NAME
    assert default.is_spelling_correction

    result = resolver.resolve(text, as_result=True, min_tier=tier)
    assert result.status is ResolutionStatus.NO_MATCH
    assert result.reasons == (ReasonCode.BELOW_MIN_TIER,)
    assert (result.entity_id, result.entity, result.confidence) == (None, None, None)
    assert result.candidates == ()
    assert result.match_tier is None


@pytest.mark.parametrize(
    ("text", "entity_id", "tier"),
    [
        ("Central Africa Republic", "country/CAF", MatchTier.EXACT_NAME),
        ("Untied Kingdm", "country/GBR", MatchTier.FTS),
        ("Grmany Fedral", "country/DEU", MatchTier.FUZZY),
    ],
)
def test_correction_is_marked_at_every_tier(by_domains, text, entity_id, tier):
    result = by_domains.resolve(text, as_result=True)
    assert (result.entity_id, result.match_tier) == (entity_id, tier)
    assert result.is_spelling_correction
    assert result.candidates[0].is_spelling_correction
    [row] = by_domains.bulk(values=[text], to=None).source
    assert (row.entity_id, row.is_spelling_correction) == (entity_id, True)

    strict = by_domains.resolve(text, as_result=True, min_tier="fts")
    assert strict.status is ResolutionStatus.NO_MATCH
    assert strict.reasons == (ReasonCode.BELOW_MIN_TIER,)
    [row] = by_domains.bulk(values=[text], to=None, min_tier="fts").source
    assert row.entity_id is None


def test_corrected_organization_name_is_marked(resolver):
    result = resolver.resolve("Norfnd", as_result=True)
    assert result.entity_id == "org/oecd:agency:NOR:8"
    assert result.is_spelling_correction


@pytest.mark.parametrize(
    ("text", "replaced_by"),
    [
        ("Republic of Slovakia", "country/SVN"),
        ("República de Chipre", "country/CHL"),
        # Punctuation does not hide the name, nor does a name of several words.
        ("Republic of Niue.", "country/NER"),
        ("Republic of Niue/", "country/NER"),
        ("Republic of Palpa,", "country/PLW"),
        ("Republic of North Sudan", "country/SSD"),
    ],
)
def test_correction_does_not_replace_another_name(by_domains, text, replaced_by):
    result = by_domains.resolve(text, as_result=True)
    assert result.entity_id != replaced_by
    # The candidates of a miss are its "did you mean" list.
    assert replaced_by not in {c.entity_id for c in result.candidates}
    [row] = by_domains.bulk(values=[text], to=None).source
    assert row.entity_id != replaced_by
    assert by_domains.snap(query=text, candidates=[replaced_by]) is None


def test_name_inside_a_longer_one_does_not_stop_a_correction(by_domains):
    # "Guiné" alone is a name of Guinea.
    assert by_domains.resolve_id("Republic of Guiné-Bissau") == "country/GNB"


def test_word_cut_off_to_another_name_is_still_corrected(by_domains):
    # "Gre" is a name of Greece, and the text is two edits from "greek cypriot state".
    assert by_domains.resolve_id("Gre Cypriot State") == "country/CYP"


def test_full_text_match_needs_the_fts_tier(resolver):
    assert resolver.resolve_id(FULL_TEXT) == "country/MLI"
    assert resolver.resolve_id(FULL_TEXT, min_tier="fts") == "country/MLI"
    assert resolver.resolve_id(FULL_TEXT, min_tier="acronym") is None
    assert resolver.resolve_id(FULL_TEXT, min_tier="exact") is None


def test_developing_countries_is_not_an_exact_match(resolver):
    text = "Developing Countries"
    assert resolver.resolve_id(text) is not None
    assert resolver.resolve_id(text, min_tier="exact") is None


# ----------------------------------------------------------------------
# min_tier: decisions the bundled data does not produce on demand
# ----------------------------------------------------------------------


def _candidate(entity_id, tier, *, corrected=False, entity_type=None):
    return CandidateSummary(
        entity_id=entity_id,
        confidence=0.9,
        pack_id="org",
        entity_type=entity_type,
        match_tier=tier,
        is_spelling_correction=corrected,
    )


def _decision(status, *candidates, **fields):
    fields.setdefault("match_tier", candidates[0].match_tier if candidates else None)
    return ResolutionResult(status=status, candidates=candidates, **fields)


def _apply(result, **rules):
    policy = match_policy_options(rules.get("min_tier"), rules.get("prefer_types"))[
        "policy"
    ]
    return policy.apply(result, get_entity=lambda *_key: None)


@pytest.mark.parametrize(
    ("tier", "left"),
    [("exact", ["a"]), ("acronym", ["a", "b"]), ("fts", ["a", "b", "c"])],
)
def test_ambiguous_result_keeps_only_accepted_candidates(tier, left):
    decision = _decision(
        ResolutionStatus.AMBIGUOUS,
        _candidate("e", MatchTier.EXACT_NAME, corrected=True),
        _candidate("a", MatchTier.EXACT_NAME),
        _candidate("b", MatchTier.ACRONYM),
        _candidate("c", MatchTier.FTS),
        _candidate("d", MatchTier.FUZZY),
        reasons=(ReasonCode.AMBIGUOUS_LOW_GAP,),
    )
    result = _apply(decision, min_tier=tier)
    assert result.is_ambiguous, "a single survivor must not be promoted"
    assert [c.entity_id for c in result.candidates] == left
    assert result.match_tier is MatchTier.EXACT_NAME


def test_ambiguous_result_without_accepted_candidates_is_no_match():
    decision = _decision(
        ResolutionStatus.AMBIGUOUS,
        _candidate("c", MatchTier.FTS),
        _candidate("d", MatchTier.FUZZY),
        reasons=(ReasonCode.AMBIGUOUS_LOW_GAP,),
    )
    result = _apply(decision, min_tier="exact")
    assert result.status is ResolutionStatus.NO_MATCH
    assert result.reasons == (ReasonCode.BELOW_MIN_TIER,)


@pytest.mark.parametrize(
    ("cut_off", "tier", "status"),
    [
        (None, "exact", ResolutionStatus.AMBIGUOUS),
        (MatchTier.EXACT_NAME, "exact", ResolutionStatus.AMBIGUOUS),
        (MatchTier.FTS, "exact", ResolutionStatus.NO_MATCH),
        (MatchTier.FTS, "fts", ResolutionStatus.AMBIGUOUS),
    ],
)
def test_cut_off_evidence_that_could_hold_a_match_stays_open(cut_off, tier, status):
    decision = _decision(
        ResolutionStatus.AMBIGUOUS,
        _candidate("d", MatchTier.FUZZY),
        reasons=(ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE,),
    )
    decision._incomplete_tier = cut_off
    result = _apply(decision, min_tier=tier)
    assert result.status is status
    assert result.candidates == ()


def test_dropped_winner_does_not_hand_over_to_a_runner_up():
    decision = _decision(
        ResolutionStatus.RESOLVED,
        _candidate("d", MatchTier.FUZZY),
        _candidate("a", MatchTier.EXACT_NAME),
        entity_id="d",
        confidence=0.9,
        reasons=(ReasonCode.FUZZY_MATCH,),
    )
    result = _apply(decision, min_tier="exact")
    assert result.is_ambiguous
    assert result.entity_id is None
    assert [c.entity_id for c in result.candidates] == ["a"]


@pytest.mark.parametrize(
    ("tier", "corrected", "resolved"),
    [
        (MatchTier.EXACT_NAME, False, True),
        (MatchTier.EXACT_NAME, True, False),
        (MatchTier.FUZZY, False, False),
    ],
)
def test_tie_broken_without_a_tier_is_judged_by_its_winner(tier, corrected, resolved):
    decision = _decision(
        ResolutionStatus.RESOLVED,
        _candidate("other", MatchTier.EXACT_NAME),
        _candidate("group", tier, corrected=corrected),
        entity_id="group",
        pack_id="org",
        match_tier=None,
        is_spelling_correction=corrected,
        reasons=(ReasonCode.GROUP_PREFERENCE_TIEBREAK,),
    )
    assert _apply(decision, min_tier="exact").is_resolved is resolved


def test_near_miss_suggestions_below_the_tier_are_dropped():
    decision = _decision(
        ResolutionStatus.NO_MATCH,
        _candidate("d", MatchTier.FUZZY),
        confidence=0.6,
        reasons=(ReasonCode.BELOW_CONFIDENCE_THRESHOLD,),
    )
    result = _apply(decision, min_tier="exact")
    assert (result.candidates, result.confidence) == ((), None)
    assert result.reasons == decision.reasons


# ----------------------------------------------------------------------
# min_tier: every path
# ----------------------------------------------------------------------


@pytest.mark.parametrize("on_ambiguous", ["raise", "null", "best"])
def test_resolve_id_and_cached_reads(resolver, on_ambiguous):
    # The unrestricted ID read fills the cache with its projection first.
    for _ in range(2):
        assert resolver.resolve_id(TYPO, on_ambiguous=on_ambiguous) == "country/FRA"
        assert (
            resolver.resolve_id(TYPO, on_ambiguous=on_ambiguous, min_tier="exact")
            is None
        )
    assert resolver.resolve(TYPO, as_result=True).entity_id == "country/FRA"


def test_best_picks_among_accepted_candidates_only(resolver):
    best = resolver.resolve_id("Congo", on_ambiguous="best", min_tier="exact")
    assert best in {"country/COD", "country/COG"}
    with pytest.raises(AmbiguousResolutionError):
        resolver.resolve_id("Congo", min_tier="exact")


def test_subclass_dispatch_receives_the_rules():
    class Redirect(Resolver):
        def resolve(self, text, **options):
            return super().resolve(TYPO, **options)

    with Redirect.from_modules(module_ids=["geo.countries"], warm=False) as redirect:
        assert redirect.resolve_id("anything") == "country/FRA"
        assert redirect.resolve_id("anything", min_tier="exact") is None


def test_targets_and_views(resolver):
    assert resolver.resolve(TYPO, to="iso3") == "FRA"
    assert resolver.resolve(TYPO, to="iso3", min_tier="exact") is None
    view = resolver.to("iso3")
    assert view.resolve(TYPO, min_tier="exact") is None
    assert view.resolve("France", min_tier="exact") == "FRA"
    assert view.resolve_id(TYPO, min_tier="exact") is None
    assert view.bulk(values=["France", TYPO], min_tier="exact") == ["FRA", None]


def test_explicit_code_is_exact(resolver):
    for system, code in (("iso2", "FR"), ("iso3", "FRA")):
        assert (
            resolver.resolve_id(code, from_system=system, min_tier="exact")
            == "country/FRA"
        )


def test_code_shared_by_several_entities_is_exact_for_each():
    rows = [
        {"id": "a", "name": "Alpha", "plant": "7"},
        {"id": "b", "name": "Beta", "plant": "7"},
    ]
    with Resolver.from_records(
        rows, name="name", id="id", codes=["plant"], cache=False
    ) as records:
        with pytest.raises(AmbiguousResolutionError) as caught:
            records.resolve("7", from_system="plant", as_result=True, min_tier="exact")
        assert len(caught.value.candidates) == 2


@pytest.mark.parametrize(
    "values",
    [
        ["France", TYPO, TYPO, FULL_TEXT],
        ("France", TYPO, TYPO, FULL_TEXT),
        pd.Series(["France", TYPO, TYPO, FULL_TEXT]),
        pl.Series(["France", TYPO, TYPO, FULL_TEXT]),
    ],
    ids=["list", "tuple", "pandas", "polars"],
)
def test_bulk_shapes_and_repeated_values(resolver, values):
    assert list(resolver.bulk(values=values, to="iso3")) == ["FRA", "FRA", "FRA", "MLI"]
    for policy in ("null", "best", "raise"):
        out = resolver.bulk(
            values=values, to="iso3", min_tier="exact", on_ambiguous=policy
        )
        assert list(out) == ["FRA", None, None, None]


@pytest.mark.parametrize("output", ["series", "record", "frame"])
def test_bulk_results_report_the_abstention(resolver, output):
    batch = resolver.bulk(
        values=pd.Series(["France", TYPO]), to=None, output=output, min_tier="exact"
    )
    assert [r.status.value for r in batch.source] == ["resolved", "no_match"]
    if output == "frame":
        assert batch.values["entity_id"].tolist() == ["country/FRA", None]
        assert batch.values["value"].tolist() == ["country/FRA", None]
    assert batch.summary().no_match == 1


def test_bulk_per_row_context(resolver):
    out = resolver.bulk(
        values=["France", TYPO, TYPO],
        context={"entity_types": [["geo.country"], ["geo.country"], None]},
        to="iso3",
        min_tier="exact",
    )
    assert out == ["FRA", None, None]


def test_bulk_not_found_policy_sees_the_abstention(resolver):
    assert resolver.bulk(values=[TYPO], to="iso3", min_tier="exact", not_found="?") == [
        "?"
    ]


def test_crosswalk_entries_are_the_callers_own_decision(resolver):
    crosswalk = Crosswalk.from_dict({TYPO: "country/FRA", "France": IGNORE})
    out = resolver.bulk(
        values=[TYPO, "France", FULL_TEXT],
        to="iso3",
        min_tier="exact",
        crosswalk=crosswalk,
    )
    assert out == ["FRA", None, None]


def test_module_functions_and_accessors(resolver):
    with rk.override(resolver):
        assert rk.resolve(TYPO, to="iso3", min_tier="exact") is None
        assert rk.resolve_id(TYPO, min_tier="exact") is None
        assert rk.bulk(values=[TYPO], to="iso3", min_tier="exact") == [None]
        column = pd.Series(["France", TYPO])
        assert column.resolvekit.resolve(to="iso3", min_tier="exact").tolist() == [
            "FRA",
            None,
        ]
        assert column.resolvekit.bulk(to="iso3", min_tier="exact").tolist() == [
            "FRA",
            None,
        ]
        frame = pl.DataFrame({"c": ["France", TYPO]})
        out = frame.select(pl.col("c").resolvekit.resolve(to="iso3", min_tier="exact"))
        assert out["c"].to_list() == ["FRA", None]


@pytest.mark.parametrize("text", [TYPO, FULL_TEXT, "France", "Congo"])
def test_explain_describes_the_underlying_decision(resolver, text):
    default = resolver.resolve(text, as_result=True)
    results = [
        resolver.resolve(text, as_result=True, min_tier="exact"),
        resolver.resolve(text, as_result=True, min_tier="exact", timeout=30),
        resolver.bulk(values=[text], to=None, min_tier="exact").source[0],
    ]
    for result in results:
        try:
            card = result.explain()
        except ExplainNotAvailableError as error:  # pragma: no cover
            pytest.fail(str(error))
        assert card.entity_id == default.entity_id
        assert card.status == default.status


@pytest.mark.parametrize(
    ("value", "hint"),
    [("exat", "'exact'"), ("EXACT", "'exact'"), ("fuzzy", "'fts'"), (1, "'fts'")],
)
def test_invalid_tier_raises_on_every_entry_point(resolver, value, hint):
    calls = [
        lambda: resolver.resolve("France", min_tier=value),
        lambda: resolver.resolve(None, min_tier=value),
        lambda: resolver.resolve_id("France", min_tier=value),
        lambda: resolver.bulk(values=[], min_tier=value),
        lambda: resolver.to("iso3").resolve("France", min_tier=value),
        lambda: pl.col("c").resolvekit.resolve(to="iso3", min_tier=value),
    ]
    for call in calls:
        with pytest.raises(ValueError, match="min_tier=") as caught:
            call()
        assert hint in str(caught.value)


# ----------------------------------------------------------------------
# prefer_types
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "provider"),
    [
        ("UNAIDS", "org/oecd:provider:971"),
        ("CGIAR", "org/oecd:provider:1055"),
        ("Asian Infrastructure Investment Bank", "org/oecd:provider:1024"),
        # More agencies carry this name than a result lists.
        ("Global Environment Facility", "org/oecd:provider:811"),
    ],
)
def test_preferred_type_resolves_provider_and_agency_tie(resolver, name, provider):
    assert resolver.resolve(name, as_result=True).is_ambiguous
    for types in (PROVIDER, [PROVIDER], {PROVIDER}):
        result = resolver.resolve(
            name, as_result=True, prefer_types=types, min_tier="exact"
        )
        assert result.entity_id == provider
        assert result.reasons == (ReasonCode.TYPE_PREFERENCE_TIEBREAK,)
        assert result.match_tier is MatchTier.EXACT_NAME
        assert provider in {c.entity_id for c in result.candidates}
        assert result.explain().status is ResolutionStatus.AMBIGUOUS
    assert resolver.resolve_id(name, prefer_types=[PROVIDER]) == provider
    assert resolver.bulk(
        values=[name], to="oecd:provider", prefer_types=[PROVIDER]
    ) == [provider.rsplit(":", 1)[1]]


def test_two_preferred_matches_stay_ambiguous(resolver):
    assert resolver.resolve(
        "Congo", as_result=True, prefer_types=["geo.country"]
    ).is_ambiguous


def test_preference_changes_no_resolved_match(resolver):
    default = resolver.resolve("Norfund", as_result=True)
    assert default.is_resolved
    assert resolver.resolve("Norfund", as_result=True, prefer_types=PROVIDER) == default


@pytest.mark.parametrize(
    ("tier", "corrected", "wins"),
    [
        (MatchTier.EXACT_NAME, False, True),
        (MatchTier.EXACT_CODE, False, True),
        (MatchTier.EXACT_NAME, True, False),
        (MatchTier.ACRONYM, False, False),
        (MatchTier.FTS, False, False),
    ],
)
def test_only_a_literal_exact_match_can_be_preferred(tier, corrected, wins):
    decision = _decision(
        ResolutionStatus.AMBIGUOUS,
        _candidate("agency", MatchTier.EXACT_NAME, entity_type="org.agency"),
        _candidate("provider", tier, corrected=corrected, entity_type=PROVIDER),
        reasons=(ReasonCode.AMBIGUOUS_LOW_GAP,),
    )
    result = _apply(decision, prefer_types=[PROVIDER])
    assert result.entity_id == ("provider" if wins else None)


def test_incomplete_evidence_is_never_settled_by_preference():
    decision = _decision(
        ResolutionStatus.AMBIGUOUS,
        _candidate("provider", MatchTier.EXACT_NAME, entity_type=PROVIDER),
        reasons=(ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE,),
    )
    assert _apply(decision, prefer_types=[PROVIDER]) is decision


def test_preference_settles_a_code_shared_across_types():
    rows = [
        {"id": "a", "name": "Alpha", "plant": "7", "kind": "org.plant"},
        {"id": "b", "name": "Beta", "plant": "7", "kind": "org.depot"},
    ]
    with Resolver.from_records(
        rows,
        name="name",
        id="id",
        codes=["plant"],
        entity_type=rk.specs.Column("kind"),
        cache=False,
    ) as records:
        assert (
            records.resolve_id("7", from_system="plant", prefer_types="org.depot")
            == "custom/b"
        )
        with pytest.raises(AmbiguousResolutionError):
            records.resolve_id("7", from_system="plant", prefer_types="org")


@pytest.mark.parametrize(
    ("value", "error"),
    [([], ValueError), ("", ValueError), ([1], TypeError), (3, TypeError)],
)
def test_invalid_preferred_types_raise(resolver, value, error):
    with pytest.raises(error, match="prefer_types"):
        resolver.resolve("France", prefer_types=value)


def test_unknown_preferred_type_warns(resolver):
    with pytest.warns(UserWarning, match=f"did you mean '{PROVIDER}'"):
        result = resolver.resolve("UNAIDS", as_result=True, prefer_types=f"{PROVIDER}s")
    assert result.is_ambiguous


@pytest.mark.filterwarnings("error::UserWarning")
def test_known_preferred_types_do_not_warn(resolver):
    resolver.resolve("France", prefer_types=[PROVIDER, "org"])
    with Resolver.from_records([{"name": "Alpha"}], name="name", cache=False) as own:
        assert own.resolve_id("Alpha", prefer_types="depot") is not None
