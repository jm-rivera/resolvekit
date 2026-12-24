"""Domain scope is additive across targets with one recipe per pack."""

import pytest

from resolvekit.capabilities import (
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FullTextSearch,
    FuzzyMatching,
)
from resolvekit.capabilities._compiler import DomainAvailability, compile_capabilities
from resolvekit.capabilities._wire import decode_capabilities, encode_capabilities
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


def test_scopes_are_additive_and_preserve_scope_path():
    scoped = [FuzzyMatching()]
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


@pytest.mark.parametrize(
    ("selection", "error"),
    [
        (
            (ForDomain("custom", [ExactMatching()]),),
            r"Unknown active domain 'custom'.*ForDomain",
        ),
        ((ForDomain("org", [ExactMatching()]),), r"'geo'.*no candidate generator"),
        (
            (ExactMatching(), ForDomain("org", [ExactMatching()])),
            r"'org'.*duplicate ExactMatching.*ForDomain",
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


def test_wire_preserves_symbolic_default_scopes_and_zero():
    selection = (DefaultMatching(), ForDomain("org", [ConfidenceThreshold(0)]))
    wire = encode_capabilities(selection)
    assert wire == [
        {"type": "default_matching", "version": 1},
        {
            "type": "for_domain",
            "version": 1,
            "domain": "org",
            "capabilities": [
                {"type": "confidence_threshold", "version": 1, "value": 0.0}
            ],
        },
    ]
    assert decode_capabilities(wire) == selection


@pytest.mark.parametrize(
    "declaration",
    [
        {"type": "exact_matching", "version": True},
        {"type": "exact_matching", "version": 2},
        {"type": "unknown", "version": 1},
        {"type": "exact_matching", "version": 1, "factory": "os"},
        {"type": "confidence_threshold", "version": 1, "value": True},
    ],
)
def test_invalid_wire_declarations_are_path_qualified(declaration):
    with pytest.raises(ValueError, match=r"capabilities\[0\]"):
        decode_capabilities([declaration])
