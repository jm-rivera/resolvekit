"""``min_tier`` and ``prefer_types`` hold on every call that returns a match.

A type that no loaded module has warns in every argument that takes types.
"""

import contextlib
import json
import re
import sqlite3
import warnings
from collections.abc import Iterator
from pathlib import Path

import pandas as pd
import polars as pl
import pytest

import resolvekit as rk
import resolvekit.pandas
import resolvekit.polars
from resolvekit import (
    AmbiguousResolutionError,
    ExplainNotAvailableError,
    ResolutionContext,
    Resolver,
)
from resolvekit._core.api import modules as modules_catalogue
from resolvekit._core.api.query.match_policy import match_policy_options
from resolvekit._core.model import (
    CandidateSummary,
    MatchTier,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.capabilities import Corrections, PreferTypes, Reject
from resolvekit.errors import ResolvekitWarning
from tests.core.test_context_input import _build_country_datapack

TYPO = "Frnace"
FULL_TEXT = "Mali Republic"
PROVIDER = "org.institution"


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


# min_tier: what each tier accepts


@pytest.mark.parametrize("tier", ["exact", "acronym", "fts"])
@pytest.mark.parametrize("text", ["France", "FRA", "Norfund"])
def test_codes_names_and_aliases_meet_every_tier(resolver, text, tier):
    default = resolver.resolve(text)
    assert default.is_resolved
    assert resolver.resolve(text, min_tier=tier) == default


@pytest.mark.parametrize("tier", ["exact", "acronym", "fts"])
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (TYPO, "country/FRA"),
        ("Republic of Frnace", "country/FRA"),
        ("Turkiye", "country/TUR"),
    ],
)
def test_spelling_correction_is_below_every_tier(resolver, tier, text, expected):
    default = resolver.resolve(text)
    assert default.entity_id == expected
    assert default.match_tier is MatchTier.FUZZY
    assert default.is_spelling_correction

    result = resolver.resolve(text, min_tier=tier)
    assert result.status is ResolutionStatus.NO_MATCH
    assert result.reasons == (ReasonCode.BELOW_MIN_TIER,)
    assert (result.entity_id, result.entity, result.score) == (None, None, None)
    assert result.candidates == ()
    assert result.match_tier is None


@pytest.mark.parametrize(
    ("text", "entity_id"),
    [
        ("Central Africa Republic", "country/CAF"),
        ("Untied Kingdm", "country/GBR"),
        ("Grmany Fedral", "country/DEU"),
    ],
)
def test_correction_is_marked_as_one(by_domains, text, entity_id):
    result = by_domains.resolve(text)
    assert (result.entity_id, result.match_tier) == (entity_id, MatchTier.FUZZY)
    assert result.is_spelling_correction
    assert result.candidates[0].is_spelling_correction
    [row] = by_domains.bulk(values=[text], to=None).source
    assert (row.entity_id, row.is_spelling_correction) == (entity_id, True)

    strict = by_domains.resolve(text, min_tier="fts")
    assert strict.status is ResolutionStatus.NO_MATCH
    assert strict.reasons == (ReasonCode.BELOW_MIN_TIER,)
    [row] = by_domains.bulk(values=[text], to=None, min_tier="fts").source
    assert row.entity_id is None


def test_corrected_organization_name_is_marked(resolver):
    result = resolver.resolve("Norfnd")
    assert result.entity_id == "org/oecd:agency:NOR:8"
    assert result.is_spelling_correction


@pytest.mark.parametrize("domain", [None, "org"])
@pytest.mark.parametrize(
    ("typo", "name"),
    [
        (
            "Ministry of Labuor and Social Affairs",
            "Ministry of Labour and Social Affairs",
        ),
        ("Ministry of Economy and Finanse", "Ministry of Economy and Finance"),
        ("Ministry of Enviroment and Energy", "Ministry of Environment and Energy"),
        ("World Helth Organization", "World Health Organization"),
    ],
)
def test_a_misspelt_name_is_as_ambiguous_as_the_name(resolver, domain, typo, name):
    correct = resolver.resolve(name, domain=domain)
    result = resolver.resolve(typo, domain=domain)
    assert (result.status, result.entity_id) == (correct.status, correct.entity_id)
    assert result.is_spelling_correction
    assert {c.entity_id for c in result.candidates} == {
        c.entity_id for c in correct.candidates
    }
    for candidate in result.candidates:
        assert candidate.is_spelling_correction
        assert candidate.match_tier is MatchTier.FUZZY
    [row] = resolver.bulk(values=[typo], domain=domain).source
    assert (row.status, row.entity_id) == (result.status, result.entity_id)
    strict = resolver.resolve(typo, domain=domain, min_tier="fts")
    assert strict.status is ResolutionStatus.NO_MATCH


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
        # Not optional phrases, so nothing answers before the correction.
        ("Kingdom of Togo", "country/TON"),
        ("Commonwealth of Austria", "country/AUS"),
    ],
)
def test_correction_does_not_replace_another_name(by_domains, text, replaced_by):
    result = by_domains.resolve(text)
    assert result.entity_id != replaced_by
    # The candidates of a miss are its "did you mean" list.
    assert replaced_by not in {c.entity_id for c in result.candidates}
    [row] = by_domains.bulk(values=[text], to=None).source
    assert row.entity_id != replaced_by
    assert by_domains.snap(query=text, candidates=[replaced_by]) is None


@pytest.mark.parametrize(
    ("text", "entity_id", "corrected"),
    [
        ("Republic of Slovakia", "country/SVK", False),
        ("THE REPUBLIC OF SLOVAKIA", "country/SVK", False),
        ("República de Marrocos", "country/MAR", False),
        ("Republik Togo", "country/TGO", False),
        ("République d'Irlande", "country/IRL", False),
        ("République d\N{RIGHT SINGLE QUOTATION MARK}Irlande", "country/IRL", False),
        ("Republique de Slovaquie", "country/SVK", True),
        # A fuzzy score above that of the phrase does not decide the match.
        ("Republic of South Korea", "country/KOR", False),
        # Accents that the stored form of the whole name lacks are no misspelling.
        ("The republic of Yémen", "country/YEM", False),
        # A similar or longer name does not compete with a complete one.
        ("Republic of Iran", "country/IRN", False),
        ("República de Islanda", "country/ISL", False),
        ("Republic of Guyane", "country/GUF", False),
        ("República de Guiné", "country/GIN", False),
        ("República de Sudán", "country/SDN", False),
        ("Republic of USA", "country/USA", False),
        ("Республика Грузия", "country/GEO", False),
        ("جمهورية جورجيا", "country/GEO", False),
        # Spelling is not corrected behind a phrase.
        ("Republic of Slovakai", None, False),
        ("Republic of Irn", None, False),
        # Not in capitals, a short text may be a word or a cut-off name.
        ("Republic of Chi", None, False),
        ("REPUBLIC OF CHI", None, False),
        ("**Republic of chi**", None, False),
        # These name another state, a state of the past or something else.
        ("Republik China", None, False),
        ("Republik Vietnam", None, False),
        ("Kingdom of Benin", None, False),
        ("State of Georgia", None, False),
        ("Republic of Texas", None, False),
        ("Republic of NATO", None, False),
    ],
)
def test_country_behind_a_phrase_that_is_not_stored(
    by_domains, text, entity_id, corrected
):
    result = by_domains.resolve(text)
    assert (result.entity_id, result.is_spelling_correction) == (entity_id, corrected)
    [row] = by_domains.bulk(values=[text], to=None).source
    assert (row.entity_id, row.is_spelling_correction) == (entity_id, corrected)
    if entity_id is None:
        return

    assert (result.match_tier, result.reasons) == (
        (MatchTier.FUZZY, (ReasonCode.FUZZY_MATCH,))
        if corrected
        else (MatchTier.FTS, (ReasonCode.FTS_MATCH,))
    )
    assert any("republic of" in line for line in result.explain().winner.evidence_text)
    assert result.explain().primary_source == "geo_optional_phrase"
    exact = by_domains.resolve(entity_id.removeprefix("country/"))
    assert 0.7 < result.score < exact.score
    sources = {e.source_name for e in result.candidates[0].top_evidence}
    assert "geo_optional_phrase" in sources
    strict = by_domains.resolve_id(text, min_tier="fts")
    assert strict == (None if corrected else entity_id)
    assert by_domains.snap(query=text, candidates=[entity_id]) == entity_id


def test_country_behind_a_phrase_is_not_corrected_to_a_candidate(by_domains):
    text = "Republic of Iran"
    assert by_domains.snap(query=text, candidates=["country/IRQ"]) is None
    both = ["country/IRQ", "country/IRN"]
    assert by_domains.snap(query=text, candidates=both) == "country/IRN"


@pytest.mark.parametrize(
    ("text", "entity_id"),
    [
        ("Republic of Korea", "country/KOR"),
        ("Democratic People's Republic of Korea", "country/PRK"),
        ("Republic of Ireland", "country/IRL"),
        ("Republic of China", "country/TWN"),
        ("Republic of Congo", "country/COG"),
        ("Королевство Норвегия", "country/NOR"),
    ],
)
def test_stored_name_that_holds_a_phrase_stays_exact(by_domains, text, entity_id):
    result = by_domains.resolve(text)
    assert (result.entity_id, result.match_tier) == (entity_id, MatchTier.EXACT_NAME)
    assert not result.is_spelling_correction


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


def test_a_group_name_without_countries_is_not_an_exact_match(resolver):
    text = "Landlocked Developing"
    assert resolver.resolve_id(text) is not None
    assert resolver.resolve_id(text, min_tier="exact") is None


# min_tier: decisions the bundled data does not produce on demand


def _candidate(entity_id, tier, *, corrected=False, entity_type=None):
    return CandidateSummary(
        entity_id=entity_id,
        score=0.9,
        pack_id="org",
        entity_type=entity_type,
        match_tier=tier,
        is_spelling_correction=corrected,
    )


def _decision(status, *candidates, **fields):
    fields.setdefault("match_tier", candidates[0].match_tier if candidates else None)
    return ResolutionResult(status=status, candidates=candidates, **fields)


def _assert_refused(result, tier, *entity_ids):
    [rule] = result._applied_rules
    assert 'min_tier="exact"' in rule
    assert f"tier {tier}" in rule
    assert all(entity_id in rule for entity_id in entity_ids)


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
    assert result._applied_rules == (), "the outcome is still ambiguous"


def test_ambiguous_result_without_accepted_candidates_is_no_match():
    decision = _decision(
        ResolutionStatus.AMBIGUOUS,
        _candidate("org/d", MatchTier.FUZZY),
        _candidate("org/c", MatchTier.FTS),
        reasons=(ReasonCode.AMBIGUOUS_LOW_GAP,),
    )
    result = _apply(decision, min_tier="exact")
    assert result.status is ResolutionStatus.NO_MATCH
    assert result.reasons == (ReasonCode.BELOW_MIN_TIER,)
    _assert_refused(result, "fts", "org/c", "org/d")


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
    assert bool(result._applied_rules) is (status is ResolutionStatus.NO_MATCH)


def test_dropped_winner_does_not_hand_over_to_a_runner_up():
    decision = _decision(
        ResolutionStatus.RESOLVED,
        _candidate("org/d", MatchTier.FUZZY),
        _candidate("a", MatchTier.EXACT_NAME),
        entity_id="org/d",
        score=0.9,
        reasons=(ReasonCode.FUZZY_MATCH,),
    )
    result = _apply(decision, min_tier="exact")
    assert result.is_ambiguous
    assert result.entity_id is None
    assert [c.entity_id for c in result.candidates] == ["a"]
    _assert_refused(result, "fuzzy", "org/d")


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
        score=0.6,
        reasons=(ReasonCode.BELOW_THRESHOLD,),
    )
    result = _apply(decision, min_tier="exact")
    assert (result.candidates, result.score) == ((), None)
    assert result.reasons == (ReasonCode.BELOW_MIN_TIER,)
    assert result._applied_rules == ()


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Aviation", ReasonCode.PARTIAL_NAME),
        ("Germnyy", ReasonCode.WEAK_SPELLING_CORRECTION),
        ("East African Development Bank", ReasonCode.OTHER_DIRECTION),
    ],
)
def test_refused_match_below_the_tier_reports_the_tier(resolver, text, reason):
    assert resolver.resolve(text).reasons == (reason,)
    strict = resolver.resolve(text, min_tier="exact")
    assert strict.reasons == (ReasonCode.BELOW_MIN_TIER,)
    assert strict.candidates == ()


# min_tier: every path


@pytest.mark.parametrize("on_ambiguous", ["raise", "null", "best"])
def test_resolve_id_and_cached_reads(resolver, on_ambiguous):
    # The unrestricted ID read fills the cache with its projection first.
    for _ in range(2):
        assert resolver.resolve_id(TYPO, on_ambiguous=on_ambiguous) == "country/FRA"
        assert (
            resolver.resolve_id(TYPO, on_ambiguous=on_ambiguous, min_tier="exact")
            is None
        )
    assert resolver.resolve(TYPO).entity_id == "country/FRA"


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
    assert view.bulk(values=["France", TYPO], min_tier="exact", on_no_match="null") == [
        "FRA",
        None,
    ]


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
            records.resolve("7", from_system="plant", min_tier="exact")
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
    with pytest.warns(UserWarning, match="2 rows with a spelling correction"):
        codes = resolver.bulk(values=values, to="iso3")
    assert list(codes) == ["FRA", "FRA", "FRA", "MLI"]
    for policy in ("null", "best", "raise"):
        out = resolver.bulk(
            values=values,
            to="iso3",
            min_tier="exact",
            on_ambiguous=policy,
            on_no_match="null",
        )
        assert [None if pd.isna(code) else code for code in out] == [
            "FRA",
            None,
            None,
            None,
        ]


def test_bulk_results_report_the_abstention(resolver):
    batch = resolver.bulk(values=pd.Series(["France", TYPO]), min_tier="exact")
    assert [r.status.value for r in batch.source] == ["resolved", "no_match"]
    assert batch.summary().no_match == 1


def test_bulk_per_row_context(resolver):
    out = resolver.bulk(
        values=["France", TYPO, TYPO],
        context={"entity_types": pd.Series([["geo.country"], ["geo.country"], None])},
        to="iso3",
        min_tier="exact",
        on_no_match="null",
    )
    assert out == ["FRA", None, None]


def test_bulk_not_found_policy_sees_the_abstention(resolver):
    assert resolver.bulk(
        values=[TYPO], to="iso3", min_tier="exact", fill_value="?", on_no_match="null"
    ) == ["?"]


def test_corrections_need_no_certain_match(resolver):
    corrections = Corrections({TYPO: "country/FRA", "France": Reject()})
    selection = [*resolver.capabilities, corrections]
    with resolver.variant(capabilities=selection) as corrected:
        out = corrected.bulk(
            values=[TYPO, "France", FULL_TEXT],
            to="iso3",
            min_tier="exact",
            on_no_match="null",
        )
    assert out == ["FRA", None, None]


def test_module_functions_and_accessors(resolver):
    with rk.override(resolver):
        assert rk.resolve(TYPO, to="iso3", min_tier="exact") is None
        assert rk.resolve_id(TYPO, min_tier="exact") is None
        assert rk.bulk(
            values=[TYPO], to="iso3", min_tier="exact", on_no_match="null"
        ) == [None]
        column = pd.Series(["France", TYPO])
        codes = column.resolvekit.resolve(
            to="iso3", min_tier="exact", on_no_match="null"
        )
        assert codes[0] == "FRA"
        assert codes.isna().tolist() == [False, True]
        frame = pl.DataFrame({"c": ["France", TYPO]})
        out = frame.select(
            pl.col("c").resolvekit.resolve(
                to="iso3", min_tier="exact", on_no_match="null"
            )
        )
        assert out["c"].to_list() == ["FRA", None]


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        (TYPO, ("country/FRA", "fuzzy")),
        (FULL_TEXT, ("country/MLI", "fts")),
        ("France", None),
        ("Congo", None),
    ],
)
def test_explain_describes_the_underlying_decision(resolver, text, refused):
    default = resolver.resolve(text)
    results = [
        resolver.resolve(text, min_tier="exact"),
        resolver.resolve(text, min_tier="exact", timeout=30),
        resolver.bulk(values=[text], to=None, min_tier="exact").source[0],
    ]
    for result in results:
        try:
            card = result.explain()
        except ExplainNotAvailableError as error:  # pragma: no cover
            pytest.fail(str(error))
        assert card.entity_id == default.entity_id
        assert card.status == default.status
        if refused is None:
            assert card.applied_rules == []
            continue
        [rule] = card.applied_rules
        for part in ('min_tier="exact"', *refused):
            assert part in rule
            assert part in card.as_text()
            assert part in card.as_markdown()
        assert refused[0] in card._repr_html_()
        assert json.loads(card.as_json())["applied_rules"] == [rule]
    assert default.explain().applied_rules == []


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


# prefer_types


@pytest.mark.parametrize(
    ("name", "provider"),
    [
        # An agency of Peru has this acronym too.
        ("OSCE", "org/oecd:provider:978"),
    ],
)
def test_preferred_type_resolves_provider_and_agency_tie(resolver, name, provider):
    tied = resolver.resolve(name)
    assert tied.is_ambiguous
    assert tied.explain().applied_rules == []
    beaten = {c.entity_id for c in tied.candidates} - {provider}
    for types in (PROVIDER, [PROVIDER], {PROVIDER}):
        result = resolver.resolve(name, prefer_types=types, min_tier="exact")
        assert result.entity_id == provider
        assert result.reasons == (ReasonCode.TYPE_PREFERENCE_TIEBREAK,)
        assert result.match_tier is MatchTier.EXACT_CODE
        assert provider in {c.entity_id for c in result.candidates}
        card = result.explain()
        assert card.status is ResolutionStatus.AMBIGUOUS
        [rule] = card.applied_rules
        for part in (f'prefer_types="{PROVIDER}"', provider, *beaten):
            assert part in rule
    [row] = resolver.bulk(values=[name], to=None, prefer_types=PROVIDER).source
    assert row.explain().applied_rules == [rule]
    assert resolver.resolve_id(name, prefer_types=[PROVIDER]) == provider
    assert resolver.bulk(
        values=[name], to="oecd:provider", prefer_types=[PROVIDER]
    ) == [provider.rsplit(":", 1)[1]]


def test_a_preference_settles_a_tie_with_longer_names_for_a_misspelt_name(resolver):
    name, typo = (
        f"Agency for {word} Development" for word in ("International", "Inetrnational")
    )
    preferred = "org.government_organization"
    assert resolver.resolve(typo).is_ambiguous
    for text in (name, typo):
        result = resolver.resolve(text, prefer_types=preferred)
        assert result.entity_id == "org/oecd:agency:USA:1"
        assert result.reasons == (ReasonCode.TYPE_PREFERENCE_TIEBREAK,)
        assert result.is_spelling_correction == (text == typo)
    assert result.match_tier is MatchTier.FUZZY
    strict = resolver.resolve(typo, prefer_types=preferred, min_tier="fts")
    assert strict.status is ResolutionStatus.NO_MATCH


@pytest.mark.parametrize("text", ["Congo", "SoftBank"])
def test_a_preference_that_names_no_single_match_leaves_the_tie(resolver, text):
    assert resolver.resolve(text, prefer_types=["geo.country"]).is_ambiguous


def test_preference_changes_no_resolved_match(resolver):
    default = resolver.resolve("Norfund")
    assert default.is_resolved
    assert resolver.resolve("Norfund", prefer_types=PROVIDER) == default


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
def test_invalid_types_raise_the_same_error(resolver, value, error):
    messages = set()
    for argument, call in (
        ("prefer_types", lambda: resolver.resolve("France", prefer_types=value)),
        ("PreferTypes", lambda: PreferTypes(value)),
        ("entity_type", lambda: resolver.suggest("Fra", entity_type=value)),
        ("entity_type", lambda: resolver.suggest("", entity_type=value)),
        ("entity_type", lambda: resolver.within("Europe", entity_type=value)),
    ):
        with pytest.raises(error, match=argument) as raised:
            call()
        messages.add(str(raised.value).removeprefix(argument))
    assert len(messages) == 1


def test_only_context_takes_an_empty_collection_of_types(resolver):
    assert resolver.resolve_id("France", context={"entity_types": []}) == "country/FRA"
    with pytest.raises(ValueError, match="entity_types"):
        resolver.resolve("France", context={"entity_types": ["", "geo.country"]})


def test_unknown_preferred_type_warns(resolver):
    with pytest.warns(UserWarning, match=f"did you mean '{PROVIDER}'"):
        result = resolver.resolve("OSCE", prefer_types=f"{PROVIDER}s")
    assert result.is_ambiguous


def test_types_that_are_not_loaded_give_the_same_warning(countries):
    def filtered(kind):
        return countries.resolve("France", context={"entity_types": [kind]})

    calls = (
        ("prefer_types", lambda k: countries.resolve("France", prefer_types=k)),
        ("entity_type", lambda k: countries.suggest("Fra", entity_type=k)),
        ("entity_types", filtered),
        ("entity_type", lambda k: countries.within("Europe", entity_type=k)),
    )
    for kind, named in (("geo.city", "geo.cities"), ("geo.countyr", "geo.country")):
        messages = set()
        for argument, call in calls:
            (message,) = _context_warnings(lambda c=call, k=kind: c(k))
            assert named in message
            assert message.startswith(f"{argument}:")
            messages.add(message.removeprefix(argument))
        assert len(messages) == 1
    # The name of a domain stands for its types.
    for argument, call in calls:
        assert _context_warnings(lambda c=call: c("geo")) == [], argument
    assert filtered("geo").entity_id == "country/FRA"
    # Nothing is looked up for these calls, and data without records has no types.
    for text, timeout in ((" ", None), ("fra", 0), ("fra", 1e-12)):
        call = lambda t=text, s=timeout: countries.suggest(  # noqa: E731 - one call
            t, entity_type="x", timeout=s
        )
        # Too short a time has a warning of its own.
        messages = _context_warnings(call)
        assert not [m for m in messages if m.startswith("entity_type")]
    with Resolver.from_records([], name="name", domain="fund", cache=False) as empty:
        for call in (
            lambda: empty.suggest("fra", entity_type="fund"),
            lambda: empty.resolve("fra", prefer_types="fund"),
            lambda: empty.resolve("fra", context={"entity_types": ["fund"]}),
        ):
            assert _context_warnings(call) == []


@pytest.mark.filterwarnings("error::UserWarning")
def test_known_preferred_types_do_not_warn(resolver):
    resolver.resolve("France", prefer_types=[PROVIDER, "org"])
    with Resolver.from_records([{"name": "Alpha"}], name="name", cache=False) as own:
        assert own.resolve_id("Alpha", prefer_types="custom") == "custom/0"
        with pytest.warns(UserWarning, match="depot"):
            own.resolve_id("Alpha", prefer_types="depot")
    with pytest.warns(UserWarning, match="depot"):
        Resolver.from_records(
            [{"name": "Alpha"}], name="name", capabilities=[PreferTypes("depot")]
        ).close()


# context: types and parents that no loaded module has


@pytest.fixture(scope="module")
def countries() -> Iterator[Resolver]:
    """Only ``geo.countries``, whatever data packs are cached."""
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as shared:
        yield shared


_SURFACES = {
    "resolve": lambda r, c: r.resolve("France", context=c),
    "resolve_id": lambda r, c: r.resolve_id("France", context=c),
    "bulk": lambda r, c: r.bulk(values=["France", "France", "Spain"], context=c),
    "bulk_per_row": lambda r, c: r.bulk(
        values=["France", "France"],
        context=dict(c) | {"country": pd.Series(["FR", "FR"])},
    ),
    "parse": lambda r, c: r.parse("France and Spain", context=c),
    "snap": lambda r, c: r.snap(query="Frnace", candidates=["France"], context=c),
    "search": lambda r, c: r.diagnostics.search(
        "France", context=ResolutionContext(**c)
    ),
}


# Calls that end before a lookup, for empty text or a spent budget.
_EMPTY = {
    "resolve": lambda r, c: r.resolve("  ", context=c),
    "resolve_sentinel": lambda r, c: r.resolve("N/A", context=c),
    "resolve_id": lambda r, c: r.resolve_id("", context=c),
    "bulk": lambda r, c: r.bulk(values=["", None, "N/A"], context=c),
    "bulk_no_rows": lambda r, c: r.bulk(values=[], context=c),
    "parse": lambda r, c: r.parse("", context=c),
    "parse_bulk": lambda r, c: r.parse_bulk(values=["", None], context=c),
    "snap": lambda r, c: r.snap(query="", candidates=["country/FRA"], context=c),
    "snap_no_candidates": lambda r, c: r.snap(query="Fr", candidates=[], context=c),
    "search": lambda r, c: r.diagnostics.search("", context=c),
}
_SPENT = {
    "resolve_spent": lambda r, c: r.resolve("France", context=c),
    "bulk_spent": lambda r, c: r.bulk(values=["Fr"], context=c, on_error="null"),
    "parse_spent": lambda r, c: r.parse("France", context=c, timeout=1e-12),
}


def _context_warnings(call) -> list[str]:
    """Run *call* and return the ``ResolvekitWarning`` messages raised at this file."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        call()
    found = [w for w in caught if issubclass(w.category, ResolvekitWarning)]
    assert all(w.filename == __file__ for w in found)
    return [str(w.message) for w in found]


class TestUnmatchableContext:
    @pytest.mark.parametrize("surface", _SURFACES)
    def test_every_surface_warns_once(self, countries, surface) -> None:
        context = {"entity_types": {"geo.city"}}
        (message,) = _context_warnings(lambda: _SURFACES[surface](countries, context))
        assert "geo.cities" in message

    @pytest.mark.parametrize(
        ("context", "named"),
        [
            ({"entity_types": {"geo.countyr"}}, "'geo.country'"),
            ({"entity_types": {"geo.country", "org.institution"}}, "org.institutions"),
            (ResolutionContext(entity_types=frozenset({"geo.city"})), "geo.cities"),
            ({"parent_ids": ["country/XXX"]}, "'country/XXX'"),
            (ResolutionContext(parent_ids=["country/XXX"]), "'country/XXX'"),
            ({"country": "ZZ"}, "'ZZ'"),
            ({"country": "XXX"}, "'XXX'"),
        ],
    )
    def test_warning_names_the_value(self, countries, context, named) -> None:
        (message,) = _context_warnings(
            lambda: countries.resolve("France", context=context)
        )
        assert named in message

    @pytest.mark.parametrize(
        "context",
        [
            {"entity_types": {"geo.country"}},
            {"country": "France"},
            {"country": "FRA"},
            {"parent_ids": ["country/FRA"]},
            # Countries link to this group, and no loaded module describes it.
            {"parent_ids": ["groups/OECD"]},
        ],
    )
    def test_matchable_context_is_silent(self, countries, context) -> None:
        call = lambda: countries.resolve("France", context=context)  # noqa: E731 - one call, twice
        assert _context_warnings(call) == []
        assert _context_warnings(call) == []

    @pytest.mark.parametrize(
        ("name", "entity_id"),
        [
            ("Kosovo", "country/XKS"),
            ("British Antarctic Territory", "country/ATB"),
            ("Dronning Maud Land", "country/ATN"),
            ("Metropolitan France", "country/FXX"),
        ],
    )
    def test_named_country_without_an_alpha_2_code_is_selected(
        self, countries, name, entity_id
    ) -> None:
        found = []

        def call() -> None:
            for text in (name, "Kenya"):
                found.append(countries.resolve_id(text, context={"country": name}))

        assert _context_warnings(call) == []
        assert found == [entity_id, None]

    @pytest.mark.parametrize("namespace", ["geo", "mine"])
    @pytest.mark.parametrize("record_id", ["ATL", "atl"])
    def test_named_country_without_any_iso_code_is_silent(
        self, namespace, record_id
    ) -> None:
        with Resolver.from_records(
            [{"id": record_id, "name": "Atlantis"}],
            domain="geo",
            namespace=namespace,
            name="name",
            id="id",
            entity_type="geo.country",
            cache=False,
            warm=False,
        ) as own:
            found = []
            call = lambda: found.append(  # noqa: E731 - one call
                own.resolve("Atlantis", context={"country": "Atlantis"})
            )
            assert _context_warnings(call) == []
            assert found[0].is_resolved

    @pytest.mark.parametrize("country", ["UK", "United Kingdom"])
    def test_own_country_keeps_a_code_that_stands_for_another(self, country) -> None:
        with Resolver.from_records(
            [{"id": "1", "name": "United Kingdom", "code": "UK"}],
            domain="geo",
            namespace="mine",
            name="name",
            id="id",
            codes={"iso2": "code"},
            entity_type="geo.country",
            cache=False,
        ) as own:
            found = own.resolve_id("United Kingdom", context={"country": country})
            assert found == "mine/1"

    def test_store_failure_is_left_to_the_pipeline(self) -> None:
        context = ResolutionContext(parent_ids=["country/XXX"], country="ZZ")

        def fail() -> None:
            raise sqlite3.OperationalError("disk I/O error")

        with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as broken:
            store = broken._runner.store_for_domain("geo")
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(store, "_connection", fail)

                def query() -> None:
                    result = broken.resolve("France", context=context)
                    assert result.status == ResolutionStatus.ERROR
                    for surface in ("bulk", "snap"):
                        with pytest.raises(rk.ResolutionError):
                            _SURFACES[surface](broken, context)

                assert _context_warnings(query) == []
            # The failed check did not record the parent or the code as found.
            parent, country = _context_warnings(
                lambda: broken.resolve("France", context=context)
            )
            assert "'country/XXX'" in parent
            assert "'ZZ'" in country

    @pytest.mark.parametrize(
        ("module_ids", "count"),
        [
            (["org.governments"], 0),
            (["geo.regions"], 0),
            (["geo.countries"], 1),
            (["org.governments", "geo.countries"], 1),
        ],
    )
    def test_unknown_country_warns_and_filters_only_beside_countries(
        self, module_ids, count
    ) -> None:
        with Resolver.from_modules(module_ids=module_ids, warm=False) as resolver:
            plain = resolver.resolve("France")
            hinted = []
            caught = _context_warnings(
                lambda: hinted.append(
                    resolver.resolve("France", context={"country": "ZZ"})
                )
            )
        assert len(caught) == count
        assert hinted[0].entity_id == (None if count else plain.entity_id)

    def test_catalogue_is_read_once(self, monkeypatch) -> None:
        reads = []
        listing = modules_catalogue.modules

        def counted():
            reads.append(1)
            return listing()

        monkeypatch.setattr(modules_catalogue, "modules", counted)
        context = {"entity_types": {"geo.city"}}
        with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as fresh:
            _context_warnings(lambda: fresh.resolve("France", context=context))
            first = len(reads)
            _context_warnings(lambda: fresh.resolve("France", context=context))
        assert len(reads) == first

    def test_documented_entity_types_exist(self) -> None:
        catalogue = rk.modules()
        known = {kind for module in catalogue for kind in module.entity_types}
        known |= {module.module_id for module in catalogue}
        root = Path(__file__).parents[2]
        named = {
            name
            for page in [root / "README.md", *(root / "docs").rglob("*.md")]
            for name in re.findall(
                r"""["']((?:geo|org)\.[a-z0-9_]+)["']""",
                page.read_text(encoding="utf-8"),
            )
        }
        assert named - known == set()

    # The filter accepts admin areas for "geo.city".
    @pytest.mark.parametrize("kind", ["geo.city", "geo.admin1"])
    def test_types_of_your_own_datapack_are_those_of_its_records(
        self, tmp_path, kind
    ) -> None:
        pack = _build_country_datapack(tmp_path)
        assert '"geo.countries"' in (pack / "metadata.json").read_text()
        with contextlib.closing(sqlite3.connect(pack / "entities.sqlite")) as db, db:
            db.execute("UPDATE entities SET entity_type = ?", [kind])
        context = {"entity_types": {"geo.city"}}
        with Resolver.from_datapacks(datapack_paths=[pack], warm=False) as own:
            assert own.available_entity_types() == {kind}
            assert (
                _context_warnings(lambda: own.resolve("France", context=context)) == []
            )

    @pytest.mark.parametrize(
        "module_ids",
        [
            ["org.institutions"],
            ["org.governments", "geo.regions"],
            ["org.governments", "geo.countries"],
        ],
    )
    def test_donor_scope_needs_no_country_data(self, module_ids) -> None:
        with Resolver.from_modules(module_ids=module_ids, warm=False) as orgs:
            for parent, count in (("country/KEN", 0), ("country/XXX", 1), ("KEN", 1)):
                context = {"parent_ids": [parent]}
                caught = _context_warnings(
                    lambda c=context: orgs.resolve("x", context=c)
                )
                assert len(caught) == count, parent

    @pytest.mark.parametrize("surface", [*_EMPTY, *_SPENT])
    def test_no_warning_or_read_without_a_lookup(self, surface, monkeypatch) -> None:
        call = (_EMPTY | _SPENT)[surface]
        with Resolver.from_modules(
            module_ids=["geo.countries"],
            warm=False,
            default_timeout=1e-12 if surface in _SPENT else None,
        ) as fresh:
            reads = []
            store = fresh._runner.store_for_domain("geo")
            for method in ("get_entity", "get_reverse_relations", "lookup_code"):
                monkeypatch.setattr(store, method, lambda *_, **__: reads.append(1))
            context = ResolutionContext(
                parent_ids=["country/XXX", "country/YYY"],
                entity_types=frozenset({"geo.city"}),
                country="ZZ",
            )
            assert _context_warnings(lambda: call(fresh, context)) == []
        assert reads == []

    def test_bulk_checks_the_context_once_a_row_needs_it(self, countries) -> None:
        context = ResolutionContext(parent_ids=["country/XXX"])
        values = ["", None, "France", "Spain"]
        query = lambda: countries.bulk(values=values, context=context)  # noqa: E731 - one call, twice
        assert len(_context_warnings(query)) == 1
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            with pytest.raises(UserWarning):
                countries.bulk(values=values, context=context, on_error="null")

    def test_added_rows_have_their_domain_as_type(self) -> None:
        rows = [{"name": "Zubrowka Highlands"}]
        with (
            Resolver.lite(warm=False) as base,
            base.augment(rows, link_on=["name"], on_miss="mint", cache=False) as added,
        ):
            context = {"entity_types": {"geo"}}

            def query() -> None:
                assert added.resolve(rows[0]["name"], context=context).is_resolved

            assert _context_warnings(query) == []

    def test_types_of_your_own_records_are_checked(self) -> None:
        rows = [{"name": "Alpha", "kind": "depot"}, {"name": "Beta", "kind": "yard"}]
        with Resolver.from_records(
            rows, name="name", entity_type="kind", cache=False
        ) as records:
            assert records.available_entity_types() == {"depot", "yard"}
            for kind, warns in (("depot", False), ("depots", True)):
                context = {"entity_types": {kind}}
                found = _context_warnings(
                    lambda context=context: records.resolve("Alpha", context=context)
                )
                assert bool(found) is warns
