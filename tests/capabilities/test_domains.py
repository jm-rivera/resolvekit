"""A domain scope overrides the unscoped selection, with one recipe per pack."""

from itertools import permutations

import pytest

from resolvekit.capabilities import (
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FullTextSearch,
    FuzzyMatching,
    PreferTypes,
)
from resolvekit.capabilities._compiler import DomainAvailability, compile_capabilities
from resolvekit.packs.geo import GeoPack
from resolvekit.packs.org import OrgPack

_DOMAINS = {
    "geo": DomainAvailability(fts="available", spelling="partial"),
    "org": DomainAvailability(fts="available", spelling="available"),
}


def test_mixed_default_preserves_pack_order_and_policy():
    compiled = compile_capabilities(
        (DefaultMatching(), ConfidenceThreshold(1)), _DOMAINS
    )
    geo = GeoPack(plan=compiled.plans["geo"], symspell_dict_paths_large=["unused.dict"])
    org = OrgPack(plan=compiled.plans["org"])
    assert [source.name for source in geo.sources] == [
        "geo_exact_code",
        "geo_exact_name",
        "geo_folded_exact_name",
        "geo_optional_phrase",
        "geo_fts",
        "geo_symspell",
        "geo_fuzzy_retrieval",
        "geo_symspell_large",
        "geo_fuzzy_retrieval_large",
        "geo_fuzzy",
    ]
    assert [source.name for source in org.sources] == [
        "org_exact_code",
        "org_exact_name",
        "org_acronym",
        "org_folded_exact_name",
        "org_symspell",
        "org_fts",
        "org_fuzzy",
    ]
    profile = compiled.profile_for({"geo": geo, "org": org})
    geo_profile = profile.for_domain("geo")
    assert geo_profile.confidence_threshold == 1
    assert "exact code" in (geo_profile.early_accept or "")
    assert geo_profile.fuzzy_retrieval.availability == "partial"
    assert profile.for_domain("org").early_accept is None


def test_scoped_matching_replaces_the_global_selection_and_keeps_its_path():
    scoped = [FuzzyMatching(), ExactMatching()]
    selection = (ExactMatching(), ForDomain("org", scoped))
    scoped.clear()
    compiled = compile_capabilities(selection, _DOMAINS)
    geo = GeoPack(plan=compiled.plans["geo"])
    org = OrgPack(plan=compiled.plans["org"])
    assert [source.name for source in geo.sources] == [
        "geo_exact_code",
        "geo_exact_name",
    ]
    assert [source.name for source in org.sources] == [
        "org_exact_code",
        "org_exact_name",
        "org_acronym",
        "org_folded_exact_name",
        "org_symspell",
        "org_fuzzy",
    ]
    assert not compiled.profile.for_domain("geo").fuzzy_retrieval.enabled
    assert compiled.profile.for_domain("org").exact_matching.declaration == (
        "capabilities[1] → ForDomain('org') → capabilities[1] → ExactMatching"
    )
    assert compiled.profile.for_domain("org").fuzzy_retrieval.declaration == (
        "capabilities[1] → ForDomain('org') → capabilities[0] → FuzzyMatching"
    )
    assert (
        compiled.identity
        == compile_capabilities(
            (
                ForDomain("geo", [ExactMatching()]),
                ForDomain("org", [FuzzyMatching(), ExactMatching()]),
            ),
            _DOMAINS,
        ).identity
    )


_ALL = ("exact_matching", "full_text_search", "fuzzy_matching")


@pytest.mark.parametrize(
    ("selection", "geo", "org"),
    [
        ((ExactMatching(), ForDomain("org", [DefaultMatching()])), _ALL[:1], _ALL),
        ((DefaultMatching(), ForDomain("org", [ExactMatching()])), _ALL, _ALL[:1]),
        # The methods are one selection, so a scope does not add to the global one.
        ((ExactMatching(), ForDomain("org", [FuzzyMatching()])), _ALL[:1], _ALL[2:]),
        # A scope without a method keeps the global one.
        ((ExactMatching(), ForDomain("org", [PreferTypes("a")])), _ALL[:1], _ALL[:1]),
        # Two scopes of one domain form one selection.
        (
            (
                ForDomain("org", [FuzzyMatching()]),
                DefaultMatching(),
                ForDomain("org", [ExactMatching()]),
            ),
            _ALL,
            (_ALL[0], _ALL[2]),
        ),
    ],
)
def test_scoped_matching_in_any_order(selection, geo, org):
    for ordered in permutations(selection):
        compiled = compile_capabilities(ordered, _DOMAINS)
        methods = {domain: names for domain, names, *_ in compiled.identity}
        assert methods == {"geo": geo, "org": org}


def test_overridden_full_text_search_needs_no_index():
    selection = (FullTextSearch(), ForDomain("org", [ExactMatching()]))
    domains = {**_DOMAINS, "org": DomainAvailability(fts="unavailable")}
    profile = compile_capabilities(selection, domains).profile
    assert profile.for_domain("geo").full_text_search.enabled
    assert not profile.for_domain("org").full_text_search.enabled


def test_later_rule_wins_and_a_scoped_one_beats_a_global_one():
    compiled = compile_capabilities(
        (
            ConfidenceThreshold(0.5),
            PreferTypes("org.a"),
            ForDomain("org", [ConfidenceThreshold(0.6), PreferTypes("org.b")]),
            ForDomain("org", [ConfidenceThreshold(0.7), PreferTypes("org.c")]),
            ConfidenceThreshold(0.8),
            PreferTypes(["org.e", "org.d"]),
        ),
        _DOMAINS,
    )
    geo, org = map(compiled.profile.for_domain, ("geo", "org"))
    assert (geo.confidence_threshold, org.confidence_threshold) == (0.8, 0.7)
    assert geo.preferred_types == ("org.d", "org.e")
    assert geo.preference_declaration == "capabilities[5] → PreferTypes"
    assert org.preferred_types == ("org.c",)
    assert org.preference_declaration == (
        "capabilities[3] → ForDomain('org') → capabilities[1] → PreferTypes"
    )
    assert (compiled.plans["geo"].threshold, compiled.plans["org"].threshold) == (
        0.8,
        0.7,
    )


@pytest.mark.parametrize(
    ("selection", "error"),
    [
        (
            (ForDomain("custom", [ExactMatching()]),),
            r"Unknown active domain 'custom'.*ForDomain",
        ),
        ((ForDomain("org", [ExactMatching()]),), r"'geo'.*no candidate generator"),
        (
            (
                ExactMatching(),
                ForDomain("org", [ExactMatching()]),
                ForDomain("org", [DefaultMatching()]),
            ),
            r"'org'.*duplicate ExactMatching.*ForDomain",
        ),
        (
            (
                ForDomain("geo", [FuzzyMatching()]),
                ForDomain("org", [FuzzyMatching()]),
                ExactMatching(),
                DefaultMatching(),
            ),
            r"duplicate ExactMatching: capabilities\[2\].*capabilities\[3\]",
        ),
        (
            (ForDomain("org", [ForDomain("geo", [ExactMatching()])]),),
            r"Nested domain scope",
        ),
        ((ForDomain("org", []),), r"Empty domain scope"),
    ],
)
def test_invalid_scope(selection, error):
    with pytest.raises(ValueError, match=error):
        compile_capabilities(selection, _DOMAINS)


def test_org_without_dictionary_requires_another_generator():
    domains = {"org": DomainAvailability(spelling="unavailable")}
    with pytest.raises(ValueError, match=r"'org'.*requires a spelling dictionary"):
        compile_capabilities((FuzzyMatching(),), domains)
    profile = compile_capabilities((DefaultMatching(),), domains).profile.for_domain(
        "org"
    )
    assert not profile.fuzzy_retrieval.enabled
    assert profile.fuzzy_reranking.enabled


def test_explicit_fts_known_unavailable_differs_from_partial_coverage():
    selection = (ExactMatching(), FullTextSearch())
    with pytest.raises(ValueError, match=r"full-text index missing.*FullTextSearch"):
        compile_capabilities(selection, {"geo": DomainAvailability(fts="unavailable")})
    profile = compile_capabilities(
        selection, {"geo": DomainAvailability(fts="partial")}
    ).profile.for_domain("geo")
    assert profile.full_text_search.enabled
    assert profile.full_text_search.availability == "partial"


def test_custom_fuzzy_size_boundary():
    for count, state in ((25_000, "conditional"), (25_001, "unavailable")):
        domains = {"custom": DomainAvailability(count_fuzzy_names=lambda n=count: n)}
        assert (
            compile_capabilities((DefaultMatching(),), domains)
            .profile.for_domain("custom")
            .fuzzy_retrieval.availability
        ) == state
    with pytest.raises(ValueError, match=r"25,000-name fuzzy retrieval cap"):
        compile_capabilities(
            (FuzzyMatching(),),
            {"custom": DomainAvailability(count_fuzzy_names=lambda: 25_001)},
        )
