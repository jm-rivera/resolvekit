"""Tests for the deny-list gate.

"and" is not in the deny-list. Matching is casefolded, so listing it would also
drop "AND", Andorra's alpha-3 code. The case channel drops the conjunction with
``reason="code_case_mismatch"``.
"""

from __future__ import annotations

import importlib.resources
import json
from collections.abc import Iterator

import pytest

from resolvekit import Resolver
from resolvekit._core.util.sentinel import DEFAULT_BLOCKLIST


@pytest.fixture(scope="module")
def bundled() -> Iterator[Resolver]:
    with Resolver.from_modules(module_ids=["geo.countries"]) as resolver:
        yield resolver


def test_common_stopwords_are_denied() -> None:
    from resolvekit._core.parse.denylist import is_denied

    assert is_denied("of")
    assert is_denied("the")
    assert is_denied("or")
    assert is_denied("a")
    assert is_denied("an")
    assert is_denied("in")
    assert is_denied("on")
    assert is_denied("at")
    assert is_denied("to")
    assert is_denied("is")
    assert is_denied("as")
    assert is_denied("by")


def test_multilingual_stopwords_are_denied() -> None:
    from resolvekit._core.parse.denylist import is_denied

    assert is_denied("et")  # French/Latin "and"
    assert is_denied("y")  # Spanish "and"
    assert is_denied("und")  # German "and"
    assert is_denied("de")  # French/Spanish "of/from"
    assert is_denied("la")  # French/Spanish "the"
    assert is_denied("le")  # French "the"


def test_common_noun_place_alias_homographs_are_denied() -> None:
    """Common English nouns that collide with foreign-language place aliases are denied.

    "island" and "islands" match Iceland's Danish/German/Norwegian alias "Island"
    (country/ISL) at high score.  The bare noun must be denied so sentences
    like "a small island off Norway" do not produce a country/ISL entity.
    """
    from resolvekit._core.parse.denylist import is_denied

    assert is_denied("island")
    assert is_denied("islands")
    assert is_denied("Island")
    assert is_denied("Islands")

    # Multi-word surfaces containing "islands" are NOT denied: leftmost-longest
    # AC matching emits the full alias, not a bare "islands" token.
    assert not is_denied("Solomon Islands")
    assert not is_denied("Faroe Islands")
    assert not is_denied("Marshall Islands")


@pytest.mark.parametrize(
    ("text", "surfaces"),
    [
        ("Die Regierung von Island stimmte zu.", ["Island"]),
        ("Island und Norwegen", ["Island", "Norwegen"]),
        ("Von Island", ["Island"]),
        ("In Island gibt es Vulkane.", ["Island"]),
        ("Jeg er fra Island.", ["Island"]),
        ("Island är en ö.", ["Island"]),
        # In English.
        ("The Island is big.", []),
        ("Ursula von der Leyen visited the Island.", []),
        # With German names in English.
        ("Ludwig von Mises bought an Island in Maine.", []),
        ("Island hopping with Ursula von der Leyen.", []),
        ("We saw Das Boot on an Island.", []),
        ("We visited the\nIsland near Karl und Hans.", []),
        # In small letters, on another line, and in a longer name.
        ("Die island ist klein.", []),
        ("Das ist alles.\nIsland", []),
        ("Long Beach Island ist schmal.", []),
        ("Island Records ist eine Firma.", []),
        ("Die Coney-Island-Bahn ist alt.", []),
        ("Die Coney\u2011Island\u2011Bahn ist alt.", []),
    ],
)
def test_island_is_iceland_only_in_a_text_of_its_languages(
    bundled: Resolver, text: str, surfaces: list[str]
) -> None:
    assert [entity.surface for entity in bundled.parse(text)] == surfaces


@pytest.mark.parametrize(
    ("text", "surfaces"),
    [
        ("Я не знал того человека.", []),
        ("Президент Того прибыл в Москву.", ["Того"]),  # noqa: RUF001 - Russian
        ("Der Mann sagt: Gib mir das Buch.", []),
        ("Argentina le gana a Brasil.", ["Argentina", "Brasil"]),
        ("Gana firma un acuerdo.", ["Gana"]),
        ("La CAN 2019 a lieu en Égypte.", ["Égypte"]),
        ("Andreescu (CAN) bat Williams dans le premier set.", ["CAN"]),
        ("CAN 2020 and USA 2019", ["CAN", "USA"]),
        ("La CAF organise la Coupe des champions (CAF).", []),
        ("Les pays sont USA, CAN et MEX.", ["USA", "CAN", "MEX"]),
        ("World Cup: CMR, CAF, COG", ["CMR", "CAF", "COG"]),
        ("La CAF, CAN 2019", []),
        ("La CAN/CDM est finie", []),
        ("Après la CAN, PSG joue dans la ligue", []),
        ("قضية فساد مالي منذ سنوات", []),
        ("انقلاب في مالي", ["مالي"]),
        ("الوضع خطير وفي مالي حرب", ["مالي"]),
        ("فساد إداري و مالي", []),
    ],
)
def test_a_word_of_another_language_is_no_country(
    bundled: Resolver, text: str, surfaces: list[str]
) -> None:
    assert [entity.surface for entity in bundled.parse(text)] == surfaces


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Mann", "Herr Mann"),
        ("مالي", "كان مالي هنا"),
        ("CAN", "La CAN 2019"),
        ("CAF", "the CAF Cup"),
    ],
)
def test_a_record_of_the_caller_with_such_a_name_links(name: str, text: str) -> None:
    with Resolver.from_records([{"name": name}], name="name") as own:
        assert [entity.surface for entity in own.parse(text)] == [name]


def test_entity_names_are_not_denied() -> None:
    from resolvekit._core.parse.denylist import is_denied

    assert not is_denied("chad")
    assert not is_denied("kenya")
    assert not is_denied("somalia")
    assert not is_denied("united states")


def test_iso_codes_are_not_denied() -> None:
    """ISO country codes must never appear in the deny-list.

    Matching is casefolded, so a term equal to a casefolded ISO code would also
    block the all-caps code.
    """
    from resolvekit._core.parse.denylist import is_denied

    assert not is_denied("and"), (
        "'and' must not be denied: its casefolded form matches the ISO alpha-3 "
        "code 'AND' (Andorra), which should still resolve via the case channel"
    )
    # Likewise for other codes that collide with common words
    assert not is_denied("us")  # iso2 USA
    assert not is_denied("eu")  # common org acronym
    assert not is_denied("who")  # org acronym


def test_casefold_normalization() -> None:
    from resolvekit._core.parse.denylist import is_denied

    assert is_denied("The")
    assert is_denied("THE")
    assert is_denied("tHe")

    assert is_denied("Of")
    assert is_denied("OF")


def test_each_word_in_capitals_is_a_name_alone_and_a_word_among_capitals() -> None:
    path = importlib.resources.files("resolvekit") / "_data/parse/deny_list.json"
    words = [word.upper() for word in json.loads(path.read_text("utf-8"))["capitals"]]
    with Resolver.auto(warm=False) as resolver:
        alone = resolver.parse_bulk(words)
        # Agencies of several countries share these names.
        shared = {
            "AID",
            "BIN",
            "COMMERCE",
            "JUSTICE",
            "LABOR",
            "MEN",
            "PEACE",
            "PRIVATE",
        }
        assert {span.surface for span in alone.dropped_spans} == shared
        assert [m.surface for m in alone] == [w for w in words if w not in shared]
        assert not resolver.parse_bulk([f"{word} RISES" for word in words]).entities


def test_no_phrase_links_the_name_it_holds() -> None:
    path = importlib.resources.files("resolvekit") / "_data/parse/deny_list.json"
    phrases = json.loads(path.read_text("utf-8"))["phrases"]
    with Resolver.auto(warm=False) as resolver:
        found = resolver.parse_bulk(phrases, correct_spelling=True)
        assert [mention.surface for mention in found] == []


def test_deny_list_json_ships_in_wheel() -> None:
    """The deny_list.json data file ships inside the installed package."""
    path = importlib.resources.files("resolvekit").joinpath(
        "_data/parse/deny_list.json"
    )
    assert path.is_file(), (
        "_data/parse/deny_list.json is not accessible via importlib.resources — "
        "check wheel-exclude rules in pyproject.toml"
    )

    content = json.loads(path.read_text(encoding="utf-8"))  # type: ignore[attr-defined]
    assert "version" in content
    assert "terms" in content
    assert isinstance(content["terms"], list)
    assert len(content["terms"]) > 0


def test_all_caps_forms_bypass_deny_gate() -> None:
    """All-caps surfaces skip the deny-list and reach the code channel.

    'LA' and 'IN' are wanted codes, while 'la' and 'in' are deny-listed. Only the
    gate in link_span is case-aware. is_denied() ignores case.
    """
    from resolvekit._core.parse.automaton import _RawHit
    from resolvekit._core.parse.denylist import is_denied
    from resolvekit._core.parse.result import DroppedSpan
    from resolvekit._packs.geo import GeoPack
    from tests.parse.linking import link_span

    assert is_denied("la")
    assert is_denied("La")
    assert is_denied("LA")
    assert is_denied("in")
    assert is_denied("In")
    assert is_denied("IN")

    class _StubBackend:
        """Always returns NO_MATCH, so the drop reason shows which gate fired."""

        _sentinel_blocklist = DEFAULT_BLOCKLIST

        def _resolve_one(self, text, *, context=None):
            from resolvekit._core.model.result import (
                ResolutionResult,
                ResolutionStatus,
            )

            return ResolutionResult(
                status=ResolutionStatus.NO_MATCH,
                score=None,
                candidates=[],
                reasons=[],
                query_text=text,
            )

        def _parse_policy_for(self, pack_id):
            return GeoPack.parse_policy

    stub = _StubBackend()

    for lower_surface in ("la", "La"):
        hit = _RawHit(
            start=0,
            end=len(lower_surface),
            surface=lower_surface,
            entity_ids=[],
            pack_id="geo",
            code_shaped=False,
        )
        outcome = link_span(
            hit,
            backend=stub,
            base_context=None,
            min_score=None,
            ctx_cache={},
            include_nil=True,
        )
        assert isinstance(outcome, DroppedSpan) and outcome.reason == "deny_list", (
            f"Expected deny_list drop for {lower_surface!r}, got {outcome!r}"
        )

    # "LA" and "IN" pass the deny-list gate
    for caps_surface in ("LA", "IN"):
        hit = _RawHit(
            start=0,
            end=len(caps_surface),
            surface=caps_surface,
            entity_ids=[],
            pack_id="geo",
            code_shaped=False,
        )
        outcome = link_span(
            hit,
            backend=stub,
            base_context=None,
            min_score=None,
            ctx_cache={},
            include_nil=True,
        )
        assert not (
            isinstance(outcome, DroppedSpan) and outcome.reason == "deny_list"
        ), (
            f"All-caps {caps_surface!r} must NOT be dropped by deny_list gate; "
            f"got {outcome!r}"
        )

    for lower_surface in ("in", "In"):
        hit = _RawHit(
            start=0,
            end=len(lower_surface),
            surface=lower_surface,
            entity_ids=[],
            pack_id="geo",
            code_shaped=False,
        )
        outcome = link_span(
            hit,
            backend=stub,
            base_context=None,
            min_score=None,
            ctx_cache={},
            include_nil=True,
        )
        assert isinstance(outcome, DroppedSpan) and outcome.reason == "deny_list", (
            f"Expected deny_list drop for {lower_surface!r}, got {outcome!r}"
        )


def test_deny_list_gate_fires_in_parse_pipeline(parse_geo_resolver) -> None:
    """A deny-listed surface is dropped before resolution.

    The hit goes straight into link_span, so the test does not depend on the
    automaton detecting "of".
    """
    from resolvekit._core.parse.automaton import _RawHit
    from resolvekit._core.parse.result import DroppedSpan
    from tests.parse.linking import link_span

    hit = _RawHit(
        start=10,
        end=12,
        surface="of",
        entity_ids=["country/KEN"],  # as if the automaton had matched it
        pack_id="geo",
    )

    outcome = link_span(
        hit,
        backend=parse_geo_resolver,
        base_context=None,
        min_score=None,
        ctx_cache={},
        include_nil=True,
    )

    assert isinstance(outcome, DroppedSpan), (
        f"Expected DroppedSpan for 'of', got: {outcome!r}"
    )
    assert outcome.reason == "deny_list", (
        f"Expected reason='deny_list', got: {outcome.reason!r}"
    )
    assert outcome.surface == "of"


def test_deny_list_gate_fires_for_the(parse_geo_resolver) -> None:
    from resolvekit._core.parse.automaton import _RawHit
    from resolvekit._core.parse.result import DroppedSpan
    from tests.parse.linking import link_span

    hit = _RawHit(
        start=0,
        end=3,
        surface="the",
        entity_ids=[],
        pack_id="geo",
    )

    outcome = link_span(
        hit,
        backend=parse_geo_resolver,
        base_context=None,
        min_score=None,
        ctx_cache={},
        include_nil=True,
    )

    assert isinstance(outcome, DroppedSpan)
    assert outcome.reason == "deny_list"


def test_entity_names_pass_deny_gate(parse_geo_resolver) -> None:
    from resolvekit._core.parse.automaton import _RawHit
    from resolvekit._core.parse.result import DroppedSpan
    from tests.parse.linking import link_span

    for surface, entity_ids in [
        ("Kenya", ["country/KEN"]),
        ("Somalia", ["country/SOM"]),
    ]:
        hit = _RawHit(
            start=0,
            end=len(surface),
            surface=surface,
            entity_ids=entity_ids,
            pack_id="geo",
        )
        outcome = link_span(
            hit,
            backend=parse_geo_resolver,
            base_context=None,
            min_score=None,
            ctx_cache={},
            include_nil=True,
        )
        assert not (
            isinstance(outcome, DroppedSpan) and outcome.reason == "deny_list"
        ), f"Entity name {surface!r} was incorrectly denied: {outcome!r}"


def test_short_names_of_companies_with_another_use_do_not_link() -> None:
    """resolve() reads "3M" and "Amazon" as companies, and a sentence can mean more."""
    others = (
        "Exports of 3M tonnes cost $3M.",
        "The Brazilian Amazon.",
        "01 BP 1234 Ouagadougou",
        "A 100 HP pump.",
        "Jag vill att barnen ska gå i skolan.",
        "An eon ago.",
        "The power company EDF and the nurses of the RCN.",
    )
    with Resolver.auto(domains=["org"], warm=False) as resolver:
        assert resolver.resolve_id("3M") == resolver.resolve_id("3M Company")
        assert [links for text in others for links in resolver.parse(text)] == []
        found = resolver.parse("Shares of 3M Company, AT&T, E.ON and BP P.L.C. rose.")
        assert [resolver.entity(link.entity_id).name for link in found] == [
            "3M Company",
            "AT&T Inc.",
            "E.ON SE",
            "BP P.L.C.",
        ]
    own = [{"id": "five", "name": "5K"}, {"id": "bp", "name": "BP"}]
    with Resolver.from_records(own, id="id", name="name", domain="org") as resolver:
        assert [link.surface for link in resolver.parse("5K and BP")] == ["5K", "BP"]
