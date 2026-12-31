"""Custom capabilities in parse() and parse_bulk()."""

import time
import warnings
from dataclasses import replace
from unittest.mock import patch

import pytest

import resolvekit as rk
from resolvekit import Resolver
from resolvekit._core.model import (
    MatchTier,
    ReasonCode,
    ResolutionContext,
    ResolutionStatus,
)
from resolvekit._core.util.normalization import NormalizationError, TextNormalizer
from resolvekit.capabilities import (
    DefaultMatching,
    ForDomain,
    FullTextSearch,
    FuzzyMatching,
    Match,
    Reject,
)
from resolvekit.errors import ResolvekitWarning
from resolvekit.specs import Column
from tests.capabilities.helpers import Exact, Function, Inexact, near

RESOLVED = ResolutionStatus.RESOLVED
AMBIGUOUS = ResolutionStatus.AMBIGUOUS
NO_MATCH = ResolutionStatus.NO_MATCH

KENYA = "country/KEN"
WORLD_BANK = "undata-geo/G00700300"
# Two agencies with the type that detection gives "FK", which no lookup links.
USAID = "org/oecd:agency:USA:1"
AFD = "org/oecd:agency:FRA:3"
CYPRUS_AGENCY = "org/oecd:agency:CYP:1"

TEXTS = [
    "In São Tomé, Côte d'Ivoire and Cyprus met the World Bank and BMZ.",
    "Ministry of Foreign Affairs of Congo; Africa, IFAD, FK and AG found us.",
    "Trade between Bangladseh and Kenya, FK included.",
    "Federation de Russie, Turkiye and Reunion",
    "nothing to see here",
    "",
]


def exact(known=None, *, batch_size=256, name="register", **behaviour):
    return Exact(name, Function(known, **behaviour), batch_size=batch_size)


def inexact(known=None, *, batch_size=256, name="model", **behaviour):
    return Inexact(name, Function(known, **behaviour), batch_size=batch_size)


def suggest(entity_id, score=0.85):
    return [near(score, id=entity_id)]


@pytest.fixture(scope="module")
def base():
    with Resolver.auto(domains=["geo", "org"], warm=False) as resolver:
        yield resolver


def parse(base, text, *capabilities, **options):
    with base.variant(capabilities=[*base.capabilities, *capabilities]) as resolver:
        return resolver.parse(text, **options)


def links(parsed):
    return {mention.surface: mention.entity_id for mention in parsed}


def dropped(parsed, surface):
    return {span.reason for span in parsed.dropped_spans if span.surface == surface}


def facts(parsed):
    """Everything that a parse reports, without the live resolver in each result."""
    return [
        (
            mention.row_idx,
            (mention.start, mention.end, mention.surface),
            (mention.pack_id, mention.entity_id, mention.entity_type),
            (mention.status, mention.score, mention.is_spelling_correction),
            mention.resolution.to_dict(),
        )
        for mention in parsed
    ], parsed.dropped_spans


# Which mentions are sent


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"include_nil": True},
        {"correct_spelling": True},
        {"min_score": 0.9},
        {"domain": "org"},
        {"context": {"entity_types": {"geo.country"}}, "correct_spelling": True},
    ],
)
def test_capabilities_without_an_answer_change_nothing(base, options):
    selection = [*base.capabilities, exact(), inexact()]
    with base.variant(capabilities=selection) as resolver:
        assert facts(resolver.parse_bulk(values=TEXTS, **options)) == facts(
            base.parse_bulk(values=TEXTS, **options)
        )
        for text in TEXTS:
            assert facts(resolver.parse(text, **options)) == facts(
                base.parse(text, **options)
            )


def test_offsets_do_not_change(base):
    capability = exact({"Côte d'Ivoire": Match(id="country/CIV"), "FK": None})
    text = "São Tomé and Côte d'Ivoire, then Kenya."
    parsed = parse(base, text, capability)
    assert [text[m.start : m.end] for m in parsed] == [m.surface for m in parsed]
    assert [(m.start, m.end) for m in parsed] == [
        (m.start, m.end) for m in base.parse(text)
    ]


def test_a_text_in_many_documents_is_sent_once(base):
    certain, guess = exact(), inexact()
    selection = [*base.capabilities, certain, guess]
    with base.variant(capabilities=selection) as resolver:
        parsed = resolver.parse_bulk(values=["FK and Kenya"] * 100, domain=None)
        assert len(parsed) == 100
        assert sorted(certain.function.asked) == ["FK", "Kenya"]
        assert len(certain.function.calls) == 1
        guess.function.calls.clear()
        resolver.parse_bulk(values=["FK"] * 100, domain="org")
        assert guess.function.calls == [["FK"]]


def test_a_text_in_two_rounds_of_questions_is_sent_once(base):
    """Both domains correct "Cyprsu", and org does so after geo is refused."""
    capability = exact({"Cyprsu": Match(id="nowhere/1")})
    with base.variant(capabilities=[*base.capabilities, capability]) as resolver:
        policy_for = resolver._parse_policy_for

        def correct_agencies_too(pack_id):
            policy = policy_for(pack_id)
            if pack_id != "org":
                return policy
            return replace(
                policy, spelling_types=frozenset({"org.government_organization"})
            )

        with patch.object(resolver, "_parse_policy_for", correct_agencies_too):
            parsed = resolver.parse("Trade with Cyprsu", correct_spelling=True)
    assert [(span.surface, span.pack_id) for span in parsed.dropped_spans] == [
        ("Cyprsu", "geo"),
        ("Cyprsu", "org"),
    ]
    assert capability.function.calls == [["Cyprsu"]]


def test_exact_capabilities_see_each_mention_that_passes_the_gates(base):
    capability = exact()
    text = "In May their private aid reached us and the AND in Kenya, Congo, Africa, BMZ and FK."
    parsed = parse(base, text, capability)
    gated = {span.surface for span in base.parse(text).dropped_spans}
    # Ordinary words that match only a name stored in capitals stay out.
    assert {"and", "us", "private"} <= gated
    asked = set(capability.function.asked)
    assert {"AND", "Kenya", "Congo", "Africa", "BMZ", "FK"} <= asked
    assert asked.isdisjoint({"In", "in", "and", "us", "private", "the"})
    assert links(parsed) == links(base.parse(text))


def test_inexact_capabilities_see_only_unlinked_mentions(base):
    capability = inexact()
    # The names of Congo, the ministry and AID have several owners each.
    text = "FK, AG, BMZ, Kenya, Congo, AID, Africa and Ministry of Foreign Affairs"
    parse(base, text, capability, domain="org")
    assert capability.function.asked == ["FK", "AG"]


@pytest.mark.parametrize(("text", "linked"), [("| LA |", "LA"), ("FR-MF", "FR-MF")])
def test_a_suggestion_loses_every_overlap(base, text, linked):
    """Org detects "LA" and "MF" without linking them. Geo links a code there."""
    capability = inexact({"LA": suggest(USAID, 1), "MF": suggest(USAID, 1)})
    alone = parse(base, f"Sent by {text}", capability, domain="org")
    assert set(links(alone).values()) == {USAID}

    capability.function.calls.clear()
    parsed = parse(base, f"Sent by {text}", capability)
    assert links(parsed) == links(base.parse(f"Sent by {text}"))
    assert links(parsed).keys() == {linked}
    assert capability.function.asked == []


def test_an_exact_answer_leaves_nothing_to_suggest(base):
    guess = inexact()
    known = {"FK": Match(id=USAID), "AG": Match(id="nowhere/1")}
    parsed = parse(base, "FK, AG and ND", exact(known), guess, domain="org")
    assert links(parsed) == {"FK": USAID}
    assert guess.function.asked == ["ND"]


def test_an_ambiguity_between_other_names_is_sent_and_stays_ambiguous():
    rows = [
        {"key": str(number), "name": name}
        for number, name in enumerate(
            ["Cobalt Ferry", "Cobalt Ferry North", "Cobalt Ferry South", "Beetle Tools"]
        )
    ]
    capability = inexact({"Cobalt Ferry": suggest("custom/3")})
    with Resolver.from_records(
        rows,
        id="key",
        name="name",
        cache=False,
        warm=False,
        capabilities=[FullTextSearch(), FuzzyMatching(), capability],
    ) as resolver:
        [mention] = resolver.parse("The Cobalt Ferry sails")
    assert capability.function.asked == ["Cobalt Ferry"]
    assert mention.status is AMBIGUOUS
    assert "custom/3" in {c.entity_id for c in mention.resolution.candidates}


# How answers combine


def test_exact_answer_for_an_owner_settles_the_name(base):
    parsed = parse(base, "Aid to Congo", exact({"Congo": Match(id="country/COG")}))
    assert links(parsed) == {"Congo": "country/COG"}
    assert parsed[0].entity_type == "geo.country"
    assert parsed[0].resolution.reasons == (ReasonCode.CAPABILITY_MATCH,)

    # Both domains detect "Cyprus". The answer agrees with one of them.
    known = {"Cyprus": Match(id=CYPRUS_AGENCY)}
    [mention] = parse(base, "Aid to Cyprus", exact(known))
    assert (mention.entity_id, mention.pack_id) == (CYPRUS_AGENCY, "org")
    [mention] = parse(base, "Aid to Cyprus", exact({"Cyprus": Match(name="Cyprus")}))
    assert mention.entity_id == "country/CYP"


@pytest.mark.parametrize(
    ("surface", "answer"),
    [("Kenya", "country/FRA"), ("Kenya", WORLD_BANK), ("World Bank", KENYA)],
)
def test_exact_answer_for_another_entity_is_ambiguous(base, surface, answer):
    known = {surface: Match(id=answer)}
    [mention] = parse(base, f"Aid from {surface} today", exact(known))
    assert (mention.status, mention.entity_id) == (AMBIGUOUS, None)
    assert mention.resolution.reasons == (ReasonCode.CAPABILITY_CONFLICT,)
    listed = {candidate.entity_id for candidate in mention.resolution.candidates}
    assert {answer, base.resolve_id(surface)} <= listed


def test_suggestion_links_an_open_mention(base):
    [mention] = parse(base, "Sent by FK", inexact({"FK": suggest(USAID)}), domain="org")
    assert (mention.entity_id, mention.score) == (USAID, 0.85)
    assert mention.entity_type == "org.government_organization"
    assert mention.resolution.match_tier is MatchTier.SUGGESTED

    parsed = parse(
        base, "Sent by FK", inexact({"FK": suggest(USAID, 0.6)}), domain="org"
    )
    assert (links(parsed), dropped(parsed, "FK")) == ({}, {"below_threshold"})

    both = [*suggest(USAID), *suggest(AFD)]
    [mention] = parse(base, "Sent by FK", inexact({"FK": both}), domain="org")
    assert mention.status is AMBIGUOUS


def test_min_score_applies_to_suggestions(base):
    # The score of a suggestion is capped at 0.89.
    capability = inexact({"FK": suggest(USAID, 1)})
    for threshold, linked in ((0.85, True), (0.9, False)):
        parsed = parse(
            base,
            "Sent by FK",
            capability,
            domain="org",
            min_score=threshold,
        )
        assert links(parsed) == ({"FK": USAID} if linked else {})
        assert dropped(parsed, "FK") == (set() if linked else {"below_threshold"})
    # Above the cap no suggestion can link, so nothing is asked.
    assert capability.function.asked == ["FK"]


def test_a_link_below_the_threshold_is_open_and_is_not_redirected(base):
    text = "Sent by BMZ"
    own = base.resolve_id("BMZ")
    options = {"min_score": 0.88}
    assert links(base.parse(text)) == {"BMZ": own}
    assert links(base.parse(text, **options)) == {}
    capability = inexact({"BMZ": suggest(own, 0.89)})
    assert links(parse(base, text, capability, **options)) == {}
    assert capability.function.asked == ["BMZ"]
    [mention] = parse(base, text, inexact({"BMZ": suggest(USAID, 0.89)}), **options)
    assert mention.status is AMBIGUOUS
    # A suggestion below the caller's threshold says nothing.
    expected = facts(base.parse(text, include_nil=True, **options))
    for answer in (USAID, "nowhere/1"):
        capability = inexact({"BMZ": suggest(answer, 0.87)})
        parsed = parse(base, text, capability, include_nil=True, **options)
        assert facts(parsed) == expected
        assert capability.function.asked == ["BMZ"]


def test_answers_outside_the_detected_domain_or_type(base):
    # "FK" is detected as a government organization.
    for capability in (
        exact({"FK": Match(id=WORLD_BANK)}),
        inexact({"FK": suggest(WORLD_BANK)}),
    ):
        [mention] = parse(base, "Sent by FK", capability, domain="org")
        assert (mention.status, mention.entity_id) == (RESOLVED, WORLD_BANK)

    # The caller excludes the answer, so it says nothing about the mention.
    known = {"World Bank": Match(id=KENYA), "Kenya": Match(id=WORLD_BANK)}
    for text, options, entity_id in (
        ("The World Bank", {"domain": "org"}, WORLD_BANK),
        ("The Kenya", {"domain": "geo"}, KENYA),
        ("The Kenya", {"context": {"entity_types": {"geo.country"}}}, KENYA),
    ):
        [mention] = parse(base, text, exact(known), **options)
        assert mention.entity_id == entity_id


def test_a_mention_outside_every_loaded_answer(base):
    known = {"Kenya": Match(id="nowhere/1")}
    [mention] = parse(base, "Aid to Kenya", exact(known))
    assert mention.status is AMBIGUOUS
    known = {"FK": [near(1, id="nowhere/1")]}
    [mention] = parse(
        base, "Sent by FK", inexact(known), domain="org", include_nil=True
    )
    assert mention.status is NO_MATCH
    assert mention.resolution.reasons == (ReasonCode.CAPABILITY_UNKNOWN_ENTITY,)


def test_an_answer_does_not_bring_back_a_continent(base):
    itself, unknown = Match(id=base.resolve_id("Africa")), Match(id="nowhere/1")

    def answered(*answers):
        capabilities = [
            exact({"Africa": a}, name=f"m{i}") for i, a in enumerate(answers)
        ]
        return parse(base, "All of Africa", *capabilities)

    for answers in ([itself], [unknown], [itself, unknown]):
        parsed = answered(*answers)
        assert parsed.entities == []
        assert dropped(parsed, "Africa") == {"continent_excluded"}
    # Another entity contradicts the continent.
    for answers in ([Match(id=KENYA)], [Match(id=KENYA), unknown]):
        [mention] = answered(*answers)
        assert mention.status is AMBIGUOUS
    guess = inexact({"Africa": suggest(USAID)})
    assert links(parse(base, "All of Africa", guess)) == {}
    assert guess.function.asked == []


@pytest.mark.parametrize("include_nil", [False, True])
def test_a_rejected_mention_is_dropped(base, include_nil):
    guess = inexact({"FK": suggest(USAID)})
    capability = exact(dict.fromkeys(["Kenya", "FK", "Africa"], Reject()))
    text = "Kenya, FK, Africa and France"
    parsed = parse(base, text, capability, guess, include_nil=include_nil)
    assert links(parsed) == {"France": "country/FRA"}
    for surface in ("Kenya", "FK", "Africa"):
        assert dropped(parsed, surface) == {"capability_rejected"}
    assert guess.function.asked == []


def test_a_rejection_counts_only_for_mentions_in_the_domains_of_the_capability(base):
    # Both domains detect "Cyprus".
    capability = exact({"Kenya": Reject(), "Cyprus": Reject(), "World Bank": Reject()})
    text = "Kenya, Cyprus and the World Bank"
    parsed = parse(base, text, ForDomain("org", [capability]))
    assert links(parsed) == {"Kenya": KENYA, "Cyprus": "country/CYP"}
    assert dropped(parsed, "World Bank") == {"capability_rejected"}


@pytest.mark.parametrize("make", ["exact", "inexact"])
def test_a_mention_rejected_where_it_was_detected_can_mean_something_else(base, make):
    """parse() gives the answer of resolve(), without the entity that is ruled out."""
    in_geo = ForDomain("geo", [exact({"Jersey": Reject()})])
    if make == "exact":
        names = exact({"Jersey": Match(id=WORLD_BANK)}, name="names")
    else:
        names = inexact({"Jersey": suggest(WORLD_BANK)}, name="names")
    selection = [*base.capabilities, in_geo, names]
    with base.variant(capabilities=selection) as resolver:
        [mention] = resolver.parse("Made in Jersey")
        assert (mention.entity_id, mention.pack_id) == (WORLD_BANK, "org")
        assert resolver.resolve_id("Jersey") == WORLD_BANK
        listed = [one.entity_id for one in mention.resolution.candidates]
        assert "country/JEY" not in listed
        assert mention.resolution.explain().entity_id == WORLD_BANK
        assert resolver.parse("Made in Jersey", to="name")[0].output == "World Bank"
    if make == "inexact":
        [question] = names.function.questions[:1]
        assert question.domains == {"org"}
        # A suggestion for the domain that is ruled out does not count.
        there = inexact({"Jersey": suggest(KENYA)})
        parsed = parse(base, "Made in Jersey", in_geo, there)
        assert dropped(parsed, "Jersey") == {"capability_rejected"}


def test_a_rejection_against_another_answer_is_ambiguous(base):
    names = exact({"Kenya": Match(id=KENYA)}, name="names")
    [mention] = parse(base, "Aid to Kenya", exact({"Kenya": Reject()}), names)
    assert mention.resolution.reasons == (ReasonCode.CAPABILITY_CONFLICT,)


def test_a_question_about_a_mention_holds_the_context_of_the_call(base):
    capability = exact()
    parse(base, "Aid to Cyprus", capability, context={"country": "CYP"})
    [question] = capability.function.questions
    assert (question.text, question.domains) == ("Cyprus", {"geo", "org"})
    assert question.context == ResolutionContext(country="CYP")


def test_a_capability_in_one_domain_answers_only_there(base):
    capability = exact({"FK": Match(id=USAID), "Kenya": Match(id=KENYA)})
    with base.variant(
        capabilities=[*base.capabilities, ForDomain("org", [capability])]
    ) as resolver:
        resolver.parse("Kenya and FK", domain="geo")
        assert capability.function.calls == []
        assert links(resolver.parse("Sent by FK", domain="org")) == {"FK": USAID}


# Corrected spellings

BANGLADESH = "country/BGD"
RUSSIA = "country/RUS"
MISSPELT = "Trade with Bangladseh today"


@pytest.mark.parametrize("make", ["exact", "inexact"])
@pytest.mark.parametrize("answer", [BANGLADESH, KENYA, WORLD_BANK, "nowhere/1"])
def test_a_capability_confirms_or_blocks_a_correction(base, make, answer):
    capability = (
        exact({"Bangladseh": Match(id=answer)})
        if make == "exact"
        else inexact({"Bangladseh": suggest(answer)})
    )
    parsed = parse(base, MISSPELT, capability, correct_spelling=True)
    assert capability.function.asked == ["Bangladseh"]
    if answer == BANGLADESH:
        [mention] = parsed
        assert mention.entity_id == BANGLADESH
        assert mention.is_spelling_correction
        assert mention.surface == "Bangladseh"
    else:
        assert links(parsed) == {}
        assert dropped(parsed, "Bangladseh")


def test_a_correction_that_nobody_answers_stands(base):
    parsed = parse(base, MISSPELT, exact(), inexact(), correct_spelling=True)
    assert links(parsed) == {"Bangladseh": BANGLADESH}


@pytest.mark.parametrize("answer", [RUSSIA, KENYA, WORLD_BANK])
def test_a_capability_confirms_or_blocks_an_unaccented_name(base, answer):
    texts = ["Federation de Russie", "with Federation de Russie today"]
    capability = exact({texts[0]: Match(id=answer)})
    with base.variant(capabilities=[*base.capabilities, capability]) as resolver:
        parsed = resolver.parse_bulk(values=texts, domain="geo")
    assert capability.function.calls == [["Russie"], [texts[0]]]
    # The stored name inside the longer one stands when that one is blocked.
    surface = texts[0] if answer == RUSSIA else "Russie"
    assert [(m.surface, m.entity_id) for m in parsed] == [(surface, RUSSIA)] * 2
    assert all(m.is_spelling_correction == (answer == RUSSIA) for m in parsed)
    assert bool(dropped(parsed, texts[0])) == (answer != RUSSIA)


@pytest.mark.parametrize("answer", [RUSSIA, KENYA])
def test_a_suggestion_can_contest_an_unaccented_name(base, answer):
    capability = inexact({"Federation de Russie": suggest(answer)})
    [mention] = parse(base, "Federation de Russie", capability, domain="geo")
    assert capability.function.asked == ["Federation de Russie"]
    assert mention.status is (RESOLVED if answer == RUSSIA else AMBIGUOUS)
    assert mention.is_spelling_correction
    assert RUSSIA in {c.entity_id for c in mention.resolution.candidates}


# Failure and time


def test_a_failed_exact_capability_drops_its_mentions_and_warns_once(base):
    capability = exact(fails_on=["Kenya"], batch_size=1)
    selection = [*base.capabilities, capability]
    with base.variant(capabilities=selection) as resolver:
        with pytest.warns(ResolvekitWarning, match="2 mention") as caught:
            parsed = resolver.parse_bulk(
                values=["Kenya and France", "France", "to Kenya"]
            )
        assert len(caught) == 1
        assert [(m.row_idx, m.surface) for m in parsed] == [
            (0, "France"),
            (1, "France"),
        ]
        assert dropped(parsed, "Kenya") == {"capability_failed"}
        assert capability.function.asked.count("Kenya") == 1
        with pytest.warns(UserWarning, match="1 mention") as caught:
            parsed = resolver.parse("Kenya", include_nil=True)
        assert (len(caught), len(parsed)) == (1, 0)
        assert caught[0].filename == __file__


def test_a_failed_inexact_capability_keeps_the_links(base):
    capability = inexact(fails_on=["FK"])
    with pytest.warns(UserWarning, match="1 mention"):
        parsed = parse(
            base, "FK and the World Bank", capability, domain="org", include_nil=True
        )
    assert links(parsed) == {"World Bank": WORLD_BANK}
    assert dropped(parsed, "FK") == {"capability_failed"}


def test_a_failure_of_the_built_in_lookup_is_recorded_once():
    # Full-text search finds more names than it retrieves, so its result is cut off.
    names = ["Cobalt Ferry", *(f"Cobalt Ferry {number}" for number in range(600))]
    rows = [
        {"key": str(number), "name": name, "kind": "fund" if number % 50 else "firm"}
        for number, name in enumerate(names)
    ]
    rows.append({"key": "other", "name": "Beetle Tools", "kind": "firm"})
    capability = inexact({"Cobalt Ferry": suggest("custom/other")})
    with Resolver.from_records(
        rows,
        id="key",
        name="name",
        entity_type=Column("kind"),
        cache=False,
        warm=False,
        capabilities=[FullTextSearch(), capability],
    ) as resolver:
        parsed = resolver.parse(
            "The Cobalt Ferry sails", context={"entity_types": {"firm"}}
        )
    assert capability.function.asked == ["Cobalt Ferry"]
    reasons = (ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE,)
    assert parsed._pack_failures == (("custom", reasons),)
    assert "custom/other" in {c.entity_id for c in parsed[0].resolution.candidates}


def test_no_warning_without_a_failure(base):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        parse(base, TEXTS[0], exact(), inexact())


def test_an_unloaded_code_system_fails_only_its_own_mention(base):
    known = {"Kenya": Match(code=("nope", "1"))}
    with pytest.warns(ResolvekitWarning, match="1 mention"):
        parsed = parse(base, "Aid to Kenya and Mali", exact(known))
    assert links(parsed) == {"Mali": "country/MLI"}
    assert dropped(parsed, "Kenya") == {"capability_failed"}


def test_capability_time_counts_towards_the_timeout(base):
    text = "FK and the World Bank"

    def parse_in_time(capability, **options):
        with base.variant(capabilities=[*base.capabilities, capability]) as resolver:
            # Each resolver builds its index of names before the clock starts.
            resolver.parse("World Bank", domain="org")
            return resolver.parse(text, domain="org", timeout=1, **options)

    slow = {"delay": 1.2, "slow_on": "FK"}
    # Without the exact answers, no mention can be trusted.
    parsed = parse_in_time(exact(**slow))
    assert (links(parsed), parsed.timed_out) == ({}, True)
    assert dropped(parsed, "FK") == dropped(parsed, "World Bank") == {"lookup_failed"}
    # Suggestions only add to the links. "FK" is undecided without its answer.
    known = {"FK": suggest(USAID)}
    parsed = parse_in_time(inexact(known, **slow), include_nil=True)
    assert (links(parsed), parsed.timed_out) == ({"World Bank": WORLD_BANK}, True)
    assert dropped(parsed, "FK") == {"lookup_failed"}
    # A corrected spelling is a link already.
    late = inexact({"Bangladseh": suggest(KENYA)}, delay=1.2, slow_on="Bangladseh")
    with base.variant(capabilities=[*base.capabilities, late]) as resolver:
        # Load the spelling index before the clock starts.
        resolver.parse("Trade with Kenyaa today", correct_spelling=True)
        parsed = resolver.parse(MISSPELT, correct_spelling=True, timeout=1)
    assert (links(parsed), parsed.timed_out) == ({"Bangladseh": BANGLADESH}, True)
    # A late reply without a suggestion is late too.
    parsed = parse_in_time(inexact(**slow))
    assert (links(parsed), parsed.timed_out) == ({"World Bank": WORLD_BANK}, True)
    assert dropped(parsed, "FK") == {"lookup_failed"}
    parsed = parse(base, text, inexact(known, delay=0.1), domain="org")
    assert (links(parsed).get("FK"), parsed.timed_out) == (USAID, False)


def test_replies_received_in_time_are_used(base):
    values = ["Kenya, France", "Ghana", "Kenya", "Chad"]
    base.parse_bulk(values=values)
    capability = exact(batch_size=1, delay=1.1, slow_on="Ghana")
    with base.variant(capabilities=[*base.capabilities, capability]) as resolver:
        flow = resolver._resolve_flow
        searches = []

        def decide(*args, **kwargs):
            searches.append(kwargs["deadline"] - time.monotonic())
            return type(flow).decide(flow, *args, **kwargs)

        with patch.object(flow, "decide", decide):
            parsed = resolver.parse_bulk(values=values, domain="geo", timeout=1)
    assert parsed.timed_out
    assert [(m.row_idx, m.surface) for m in parsed] == [(0, "Kenya"), (0, "France")]
    assert [(span.surface, span.reason) for span in parsed.dropped_spans] == [
        ("Ghana", "lookup_failed"),
        ("Kenya", "lookup_failed"),
        ("Chad", "lookup_failed"),
    ]
    # No call and no search starts after the deadline.
    assert capability.function.asked == ["Kenya", "France", "Ghana"]
    assert min(searches) > 0

    known = {"FK": suggest(USAID), "AG": suggest(USAID), "ND": suggest(USAID)}
    guess = inexact(known, batch_size=1, delay=1.1, slow_on="AG")
    parsed = parse(base, "FK, AG and ND", guess, domain="org", timeout=1)
    assert links(parsed) == {"FK": USAID}
    assert dropped(parsed, "AG") == dropped(parsed, "ND") == {"lookup_failed"}
    assert guess.function.asked == ["FK", "AG"]


# Results


def test_an_explanation_reaches_the_same_decision_without_asking(base):
    certain = exact({"World Bank": Match(id=KENYA), "Congo": Match(id="country/COG")})
    guess = inexact({"FK": suggest(USAID), "AG": suggest(WORLD_BANK)})
    with base.variant(capabilities=[*base.capabilities, certain, guess]) as resolver:
        mentions = [
            *resolver.parse("World Bank, Congo and Kenya"),
            *resolver.parse("FK and AG", domain="org"),
        ]
        assert [mention.status for mention in mentions] == [
            AMBIGUOUS,
            RESOLVED,
            RESOLVED,
            RESOLVED,
            RESOLVED,
        ]
        calls = len(certain.function.calls), len(guess.function.calls)
        for mention in mentions:
            card = mention.resolution.explain()
            assert (card.status, card.entity_id) == (mention.status, mention.entity_id)
        assert (len(certain.function.calls), len(guess.function.calls)) == calls


def test_every_way_to_parse(base):
    known = {"Congo": Match(id="country/COG")}
    with (
        base.variant(capabilities=[*base.capabilities, exact(known)]) as resolver,
        rk.override(resolver),
    ):
        text = "Aid to Congo"
        assert resolver.parse(text, to="iso3")[0].output == "COG"
        for parsed in (
            rk.parse(text),
            rk.parse_bulk(values=[text]),
            resolver.parse_bulk(values=[text]),
        ):
            assert links(parsed) == {"Congo": "country/COG"}


def test_the_default_selection_takes_capabilities_too():
    capability = exact({"Congo": Match(id="country/COG")})
    with Resolver.auto(
        domains=["geo"], warm=False, capabilities=[DefaultMatching(), capability]
    ) as resolver:
        assert links(resolver.parse("Aid to Congo")) == {"Congo": "country/COG"}


def test_a_mention_without_a_normalized_form_is_explained():
    class Refusing(TextNormalizer):
        def normalize(self, text):
            raise NormalizationError(text)

    # The answer is combined with the match, so the outcome is not a recorded one.
    capability = exact({"Kenya": Match(id=KENYA)})
    with Resolver.from_modules(
        module_ids=["geo.countries"],
        normalizer=Refusing(),
        capabilities=[DefaultMatching(), capability],
        warm=False,
    ) as resolver:
        (hit,) = resolver.parse("Trip to Kenya", include_nil=True).entities
        card = hit.resolution.explain(verbosity="full")
    assert card.status is NO_MATCH
    assert tuple(card.reasons) == (ReasonCode.INVALID_QUERY,)
    assert not card.trace_events
