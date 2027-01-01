"""End-to-end tests for Resolver.suggest() on the data from Resolver.auto().

Tests marked requires_remote_data need tiers that the wheel does not ship.
"""

from __future__ import annotations

import unicodedata

import pytest

from resolvekit import Resolver
from resolvekit._core.model import MatchClass, SuggestionResult


@pytest.fixture(scope="module")
def resolver() -> Resolver:
    return Resolver.auto()


def test_suggest_unit_returns_ranked_list_including_usa(resolver: Resolver) -> None:
    results = resolver.suggest("unit", top_k=20)
    assert isinstance(results, list)
    assert len(results) > 0
    assert all(isinstance(r, SuggestionResult) for r in results)
    entity_ids = [r.entity_id for r in results]
    assert "country/USA" in entity_ids, (
        f"Expected country/USA in suggest('unit') results; got: {entity_ids}"
    )


def test_suggest_empty_returns_empty_list(resolver: Resolver) -> None:
    assert resolver.suggest("") == []


def test_suggest_whitespace_returns_empty_list(resolver: Resolver) -> None:
    assert resolver.suggest("   ") == []


def test_suggest_single_char_prefix_does_not_error(resolver: Resolver) -> None:
    # One character is the shortest accepted prefix
    result = resolver.suggest("u", top_k=5)
    assert isinstance(result, list)


def test_suggest_typo_fuzzy_always_surfaces_usa(resolver: Resolver) -> None:
    results = resolver.suggest("untied stat", top_k=10, fuzzy="always")
    entity_ids = [r.entity_id for r in results]
    assert "country/USA" in entity_ids, (
        f"Expected country/USA in fuzzy suggest('untied stat'); got {entity_ids}"
    )


def test_suggest_fuzzy_never_yields_no_fuzzy_class_results(resolver: Resolver) -> None:
    results = resolver.suggest("untied stat", top_k=10, fuzzy="never")
    fuzzy_results = [r for r in results if r.match_class == MatchClass.FUZZY]
    assert fuzzy_results == [], (
        f"fuzzy='never' should produce no FUZZY-class results; got: {fuzzy_results}"
    )


def test_suggest_fuzzy_results_carry_score(resolver: Resolver) -> None:
    results = resolver.suggest("untied stat", top_k=10, fuzzy="always")
    fuzzy_results = [r for r in results if r.match_class == MatchClass.FUZZY]
    if fuzzy_results:
        for r in fuzzy_results:
            assert r.fuzzy_score is not None
            assert 0.0 <= r.fuzzy_score <= 100.0


def test_suggest_non_fuzzy_results_have_none_fuzzy_score(resolver: Resolver) -> None:
    results = resolver.suggest("united", top_k=10, fuzzy="never")
    for r in results:
        assert r.match_class != MatchClass.FUZZY
        assert r.fuzzy_score is None


def test_suggest_cote_finds_cote_divoire(resolver: Resolver) -> None:
    results = resolver.suggest("cote", top_k=10)
    entity_ids = [r.entity_id for r in results]
    assert "country/CIV" in entity_ids, (
        f"Expected country/CIV in suggest('cote') via diacritic fold; got: {entity_ids}"
    )


@pytest.mark.requires_remote_data
def test_suggest_york_returns_new_york_admin1() -> None:
    """A complete non-leading word in New York is a token-prefix hit."""
    with Resolver.from_modules(module_ids=["geo.countries", "geo.admin1"]) as resolver:
        results = resolver.suggest("york", entity_type="geo.admin1", fuzzy="never")
    ny = next((r for r in results if r.entity_id == "geoId/36"), None)
    assert ny is not None
    assert ny.match_class == MatchClass.TOKEN_PREFIX


def test_suggest_matches_punctuated_country_name(resolver: Resolver) -> None:
    hit = resolver.suggest("guinea bissau", fuzzy="never")[0]
    assert (hit.entity_id, hit.match_class) == (
        "country/GNB",
        MatchClass.EXACT_PREFIX,
    )


def test_suggest_to_iso3_sets_display(resolver: Resolver) -> None:
    results = resolver.suggest("unit", top_k=10, to="iso3", entity_type="geo.country")
    usa = next((r for r in results if r.entity_id == "country/USA"), None)
    assert usa is not None
    assert usa.display == "USA", f"Expected display='USA' for iso3; got: {usa.display}"


def test_suggest_default_display_is_canonical_name(resolver: Resolver) -> None:
    results = resolver.suggest("unit", top_k=10, entity_type="geo.country")
    usa = next((r for r in results if r.entity_id == "country/USA"), None)
    assert usa is not None
    assert usa.display is not None


@pytest.mark.requires_remote_data
def test_suggest_display_is_none_when_the_entity_lacks_the_output() -> None:
    with Resolver.from_modules(module_ids=["geo.countries", "geo.admin1"]) as resolver:
        results = resolver.suggest("new yor", to="iso3")
    ny = next((s for s in results if s.entity_id == "geoId/36"), None)
    assert ny is not None
    assert ny.match_class == MatchClass.EXACT_PREFIX
    assert ny.display is None, f"expected None display on iso3 miss; got {ny.display!r}"


def test_suggest_highlight_ranges_correct_for_prefix_hit(resolver: Resolver) -> None:
    # Use "unit" (longer prefix) with a large top_k so USA / GBR surface as exact_prefix.
    results = resolver.suggest("unit", top_k=50)
    prefix_results = [
        r
        for r in results
        if r.match_class in (MatchClass.EXACT_PREFIX, MatchClass.TOKEN_PREFIX)
        and r.highlight_ranges
        and r.display is not None
    ]
    assert prefix_results, "Expected at least one prefix result with highlight_ranges"
    for r in prefix_results:
        start, end = r.highlight_ranges[0]
        assert r.display is not None
        snippet = r.display[start:end]
        from resolvekit._core.util.normalization import fold_for_match

        assert fold_for_match(snippet).startswith(fold_for_match("unit")), (
            f"highlight span {snippet!r} does not fold to start of 'unit'; "
            f"display={r.display!r}, ranges={r.highlight_ranges}"
        )


def test_suggest_highlights_the_typed_letters() -> None:
    # The accents of these names are separate characters.
    bogota = unicodedata.normalize("NFD", "Bogotá Región")
    vinh = unicodedata.normalize("NFD", "Vịnh Hạ Long")
    with Resolver.from_records(
        [
            {"name": "Guinea-Bissau"},
            {"name": "Fort St.  Louis"},
            {"name": "Yyork York"},
            {"name": bogota},
            {"name": vinh},
            {"name": "हिन्दी नगर"},
        ],
        name="name",
        cache=False,
        warm=False,
    ) as resolver:
        for query, span in (
            ("guinea bissau", "Guinea-Bissau"),
            ("st louis", "St.  Louis"),
            ("york", "York"),
            ("bogota", bogota[:7]),
            ("region", bogota[8:]),
            ("ha long", vinh[6:]),
            ("हिन्दी", "हिन्दी"),
        ):
            (hit,) = resolver.suggest(query, fuzzy="never")
            ((start, end),) = hit.highlight_ranges
            assert hit.display[start:end] == span


def test_suggest_highlights_nothing_for_a_match_on_an_alias() -> None:
    with Resolver.from_records(
        [{"name": "Belarus", "alias": "Russia White"}],
        name="name",
        aliases=["alias"],
        cache=False,
        warm=False,
    ) as resolver:
        (hit,) = resolver.suggest("rus", fuzzy="never")
        assert hit.display == "Belarus"
        assert hit.highlight_ranges == []


def test_suggest_fuzzy_highlight_ranges_are_empty(resolver: Resolver) -> None:
    """Fuzzy matches have no literal span, so highlight_ranges is empty."""
    results = resolver.suggest("untied stat", top_k=10, fuzzy="always")
    for r in results:
        if r.match_class == MatchClass.FUZZY:
            assert r.highlight_ranges == [], (
                f"Fuzzy result {r.entity_id} should have empty highlight_ranges; "
                f"got: {r.highlight_ranges}"
            )


def test_suggest_two_identical_calls_produce_identical_lists(
    resolver: Resolver,
) -> None:
    results_a = resolver.suggest("unit", top_k=10)
    results_b = resolver.suggest("unit", top_k=10)
    assert [r.entity_id for r in results_a] == [r.entity_id for r in results_b], (
        "Two identical suggest() calls returned different entity_id orderings"
    )


def test_suggest_raises_runtime_error_when_closed() -> None:
    r = Resolver.auto()
    r.close()
    with pytest.raises(RuntimeError, match="closed"):
        r.suggest("test")


def test_suggest_does_not_update_query_cache(resolver: Resolver) -> None:
    cache = resolver._query_cache
    if cache is None:
        pytest.skip("cache disabled on this resolver")

    before = cache.info()
    resolver.suggest("unit", top_k=5)
    after = cache.info()

    assert before.hits == after.hits, (
        f"Cache hits changed after suggest(): {before.hits} → {after.hits}"
    )
    assert before.misses == after.misses, (
        f"Cache misses changed after suggest(): {before.misses} → {after.misses}"
    )


def test_suggest_geo_country_results_ranked(resolver: Resolver) -> None:
    results = resolver.suggest("unit", top_k=20, entity_type="geo.country")
    for r in results:
        assert r.ranking_quality == "ranked", (
            f"geo.country result {r.entity_id} should have ranking_quality='ranked'; "
            f"got: {r.ranking_quality}"
        )


def test_suggest_continent_results_unranked(resolver: Resolver) -> None:
    """Continents have no prominence and report ranking_quality='unranked'.

    Region tiers carry containment-derived prominence and report 'ranked'.
    """
    results = resolver.suggest("afri", top_k=20, entity_type="geo.continent")
    assert results, "expected a continent result for 'afri'"
    for r in results:
        assert r.ranking_quality == "unranked", (
            f"geo.continent result {r.entity_id} should have ranking_quality='unranked'; "
            f"got: {r.ranking_quality}"
        )


def test_suggest_subregion_results_ranked(resolver: Resolver) -> None:
    """Region tiers carry containment-derived prominence, so they are 'ranked'."""
    results = resolver.suggest("afri", top_k=20, entity_type="geo.subregion")
    assert results, "expected a subregion result for 'afri'"
    for r in results:
        assert r.ranking_quality == "ranked", (
            f"geo.subregion result {r.entity_id} should have ranking_quality='ranked'; "
            f"got: {r.ranking_quality}"
        )


def test_suggest_top_k_clamped_to_100(resolver: Resolver) -> None:
    results = resolver.suggest("a", top_k=9999)
    assert len(results) <= 100


def test_suggest_top_k_clamped_to_1(resolver: Resolver) -> None:
    results = resolver.suggest("unit", top_k=0)
    assert len(results) <= 1


def test_suggest_entity_type_filter_restricts_results(resolver: Resolver) -> None:
    results = resolver.suggest("unit", top_k=20, entity_type="geo.country")
    for r in results:
        assert r.entity_type is not None
        assert r.entity_type.startswith("geo.country"), (
            f"entity_type filter 'geo.country' leaked type: {r.entity_type}"
        )


def test_suggest_domain_geo_returns_no_org_entities(resolver: Resolver) -> None:
    results = resolver.suggest("un", top_k=30, domain="geo")
    org_results = [
        r
        for r in results
        if r.pack_id == "org" or (r.entity_type or "").startswith("org.")
    ]
    assert org_results == [], (
        f"domain='geo' leaked org entities: {[(r.entity_id, r.entity_type) for r in org_results]}"
    )


def test_suggest_domain_org_returns_no_places(resolver: Resolver) -> None:
    results = resolver.suggest("un", top_k=30, domain="org")
    assert "groups/UN" in {r.entity_id for r in results}
    places = [
        r.entity_id
        for r in results
        if r.entity_type.startswith("geo.")
        and r.entity_type not in {"geo.organization", "geo.continental_union"}
    ]
    assert places == []


def test_a_type_given_as_the_domain_is_named_in_the_form_of_the_call(
    resolver: Resolver,
) -> None:
    with pytest.raises(ValueError, match=r"entity_type='geo\.country'"):
        resolver.suggest("united", domain="geo.country")


def test_suggest_domain_gives_what_that_domain_alone_gives(
    resolver: Resolver,
) -> None:
    with Resolver.auto(domains=["geo"]) as alone:
        for prefix in ("b", "c", "e", "ministry", "germny"):
            assert resolver.suggest(prefix, domain="geo") == alone.suggest(prefix)
    with Resolver.auto(domains=["org"]) as alone:
        for prefix in ("ministry", "bank of", "germny", "DEU"):
            assert resolver.suggest(prefix, domain="org") == alone.suggest(prefix)


@pytest.mark.parametrize(
    ("domain", "typo", "expected"),
    [
        (None, "Easten Europe", "Eastern Europe"),
        (None, "Eatern Asia", "Eastern Asia"),
        # Names that a user is still typing.
        ("geo", "Soouth", "South Asia"),
        ("geo", "Centrl", "Central Asia"),
    ],
)
def test_suggest_first_correction_does_not_depend_on_top_k(
    resolver: Resolver, domain: str | None, typo: str, expected: str
) -> None:
    longest = resolver.suggest(typo, top_k=10, domain=domain)
    assert longest[0].canonical_name == expected
    for top_k in range(1, 10):
        assert resolver.suggest(typo, top_k=top_k, domain=domain) == longest[:top_k]


def test_suggest_eu_surfaces_european_union_at_rank1(resolver: Resolver) -> None:
    """A query for 'EU' puts the European Union first.

    Without exact-match boosting, prominent places whose names start with 'eu'
    (such as the United States, alias 'EUA') outrank it.
    """
    results = resolver.suggest("EU", top_k=5)
    assert results, "expected at least one result for 'EU'"
    assert results[0].entity_id == "EuropeanUnion", (
        f"Expected EuropeanUnion at rank 1 for suggest('EU'); "
        f"got: {[r.entity_id for r in results]}"
    )


def test_suggest_nato_surfaces_nato_at_rank1(resolver: Resolver) -> None:
    results = resolver.suggest("NATO", top_k=5)
    assert results, "expected at least one result for 'NATO'"
    assert results[0].entity_id == "groups/NATO", (
        f"Expected groups/NATO at rank 1 for suggest('NATO'); "
        f"got: {[r.entity_id for r in results]}"
    )


def test_suggest_un_surfaces_united_nations_at_rank1(resolver: Resolver) -> None:
    results = resolver.suggest("UN", top_k=5)
    assert results, "expected at least one result for 'UN'"
    assert results[0].entity_id == "groups/UN", (
        f"Expected groups/UN at rank 1 for suggest('UN'); "
        f"got: {[r.entity_id for r in results]}"
    )


def test_suggest_oecd_surfaces_oecd_at_rank1(resolver: Resolver) -> None:
    results = resolver.suggest("OECD", top_k=5)
    assert results, "expected at least one result for 'OECD'"
    assert results[0].entity_id == "groups/OECD", (
        f"Expected groups/OECD at rank 1 for suggest('OECD'); "
        f"got: {[r.entity_id for r in results]}"
    )


def test_suggest_exact_acronym_does_not_perturb_country_ordering(
    resolver: Resolver,
) -> None:
    """Country results must not be displaced by the exact-match boost."""
    results_exact = resolver.suggest("germany", top_k=5)
    assert results_exact, "expected results for 'germany'"
    assert results_exact[0].entity_id == "country/DEU", (
        f"Expected Germany (country/DEU) at rank 1 for suggest('germany'); "
        f"got: {[r.entity_id for r in results_exact]}"
    )

    results_typo = resolver.suggest("germny", top_k=5, fuzzy="always")
    assert results_typo, "expected results for 'germny'"
    assert results_typo[0].entity_id == "country/DEU", (
        f"Expected Germany (country/DEU) at rank 1 for suggest('germny', fuzzy='always'); "
        f"got: {[r.entity_id for r in results_typo]}"
    )


@pytest.mark.parametrize(
    ("query", "first"),
    [
        ("arg", ["ARG", "DZA"]),
        ("new", ["NZL", "AUS"]),
        ("bur", ["BFA", "BDI", "MMR"]),
        ("pe", ["PER", "CHN"]),
        # Another name of a far more prominent country still comes first.
        ("am", ["USA", "ASM"]),
        ("bri", ["GBR", "VGB"]),
        # Corrections of a misspelt name are in order of prominence.
        ("iatli", ["ITA"]),
    ],
)
def test_suggest_prefers_displayed_names_to_other_names(
    resolver: Resolver, query: str, first: list[str]
) -> None:
    results = resolver.suggest(query, entity_type="geo.country")
    assert [hit.entity_id for hit in results[: len(first)]] == [
        f"country/{code}" for code in first
    ]


def test_suggest_prefers_typed_punctuation_in_bundled_data():
    with Resolver.auto(warm=False) as resolver:
        groups = {hit.entity_id for hit in resolver.suggest("G-", fuzzy="never")[:4]}
        assert groups == {"groups/G7", "groups/G8", "groups/G20", "groups/G77"}
        assert resolver.suggest("U.", fuzzy="never")[0].entity_id == "country/USA"


@pytest.mark.parametrize(
    ("typed", "expected", "match_class"),
    [
        ("Germany (DEU)", "country/DEU", MatchClass.EXACT_PREFIX),
        ("KEN - Kenya", "country/KEN", MatchClass.EXACT_PREFIX),
        # Without its marks, it is the start of "India (incl. Sikkim)".
        ("India (IN)", "country/IND", MatchClass.EXACT_PREFIX),
        ("Armenia [ARM]", "country/ARM", MatchClass.EXACT_PREFIX),
        ('"Germany (DEU)"', "country/DEU", MatchClass.EXACT_PREFIX),
        ("Germany (DEU)*", "country/DEU", MatchClass.EXACT_PREFIX),
        (
            "\uff27\uff45\uff52\uff4d\uff41\uff4e\uff59 (\uff24\uff25\uff35)",
            "country/DEU",
            MatchClass.EXACT_PREFIX,
        ),
        ("Germny (DEU)", "country/DEU", MatchClass.FUZZY),
    ],
)
def test_suggest_reads_a_name_with_its_code(
    resolver: Resolver, typed: str, expected: str, match_class: MatchClass
) -> None:
    first = resolver.suggest(typed)[0]
    assert (first.entity_id, first.match_class) == (expected, match_class)
    literal = resolver.suggest(typed, fuzzy="never")
    assert bool(literal) == (match_class is not MatchClass.FUZZY)
    assert expected not in [
        hit.entity_id for hit in resolver.suggest(typed, domain="org")
    ]


@pytest.mark.parametrize("typed", ["The Guinea", "Guinea (1)"])
def test_a_name_in_another_form_keeps_the_longer_names(
    resolver: Resolver, typed: str
) -> None:
    first, *others = [hit.entity_id for hit in resolver.suggest(typed)]
    assert first == "country/GIN"
    assert "country/GNB" in others


def test_a_half_typed_second_part_offers_the_name_that_holds_it(
    resolver: Resolver,
) -> None:
    hits = [hit.matched_name for hit in resolver.suggest("Core resources - de")]
    assert hits[0] == "Core resources - developmental"
    assert "Core resources" in hits


def test_a_complete_name_with_its_acronym_comes_before_longer_names(
    resolver: Resolver,
) -> None:
    [first] = resolver.suggest("World Health Organization (WHO)", top_k=1)
    assert first.matched_name == "World Health Organization (WHO)"


@pytest.mark.parametrize("top_k", [1, 5])
def test_suggest_puts_an_acronym_of_one_agency_first(
    resolver: Resolver, top_k: int
) -> None:
    # "Cidade do Vaticano" starts with it.
    assert resolver.suggest("cida", top_k=top_k)[0].matched_name == "CIDA"


@pytest.mark.parametrize("typed", ["Fin", "fin", "FIN"])
def test_suggest_puts_countries_before_acronyms_of_agencies(
    resolver: Resolver, typed: str
) -> None:
    first, second = resolver.suggest(typed, top_k=2)
    assert first.entity_id == "country/FIN"
    assert second.matched_name == "FIN"


def test_suggest_puts_an_institution_before_longer_names(resolver: Resolver) -> None:
    # The OECD's record holds its own name as an alias.
    results = resolver.suggest("World Health", top_k=1)
    assert [result.entity_id for result in results] == ["org/oecd:provider:928"]


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("irna", "country/IRN"),
        ("gemrnay", "country/DEU"),
        ("sao t", "country/STP"),
        ("untied sta", "country/USA"),
        ("soouth af", "country/ZAF"),
        ("republc of kenia", "country/KEN"),
        ("democratik republc of the cong", "country/COD"),
        # Names that match only as a whole
        ("Trasnjordan", "country/JOR"),
        ("Dem. Rep. Cong", "country/COD"),
        # Also names of towns
        ("Canda", "country/CAN"),
        ("Lagos", "country/LAO"),
    ],
)
def test_misspelt_starts_of_names_are_suggested(
    resolver: Resolver, typed: str, expected: str
) -> None:
    assert expected in [hit.entity_id for hit in resolver.suggest(typed)]


@pytest.mark.parametrize(
    ("typed", "absent"),
    [
        # Two wrong letters from the start of "union"
        ("reunion", {"Japan", "Soviet Union"}),
        ("sao t", {"Angola", "Samoa", "United States"}),
        ("germny", {"Greece", "Guernsey"}),
        # Towns that the default data does not have
        ("London", {"World"}),
        ("Paris", {"Pakistan", "BNP PARIBAS"}),
        ("Lisboa", {"Guernsey"}),
    ],
)
@pytest.mark.parametrize("fuzzy", ["auto", "always"])
def test_names_that_do_not_resemble_the_text_are_left_out(
    resolver: Resolver, typed: str, absent: set[str], fuzzy: str
) -> None:
    found = {hit.canonical_name for hit in resolver.suggest(typed, fuzzy=fuzzy)}
    assert not found & absent


@pytest.mark.parametrize(
    ("typed", "entity_id", "name"),
    [
        ("holl", "country/NLD", "Holland"),
        ("germ", "country/DEU", "Germany"),
        # Misspelt
        ("deutshland", "country/DEU", "Deutschland"),
        ("trasnjordan", "country/JOR", "Transjordan"),
    ],
)
def test_the_matched_name_is_given_as_stored(
    resolver: Resolver, typed: str, entity_id: str, name: str
) -> None:
    hits = {hit.entity_id: hit for hit in resolver.suggest(typed, to="iso3")}
    assert hits[entity_id].matched_name == name
