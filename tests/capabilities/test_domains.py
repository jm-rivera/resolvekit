"""A domain scope overrides the unscoped selection, with one recipe per pack."""

from itertools import permutations

import pytest

from resolvekit.capabilities import (
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FuzzyMatching,
    PreferTypes,
)
from resolvekit.capabilities._compiler import DomainAvailability, compile_capabilities

_DOMAINS = {domain: DomainAvailability() for domain in ("geo", "org")}


def test_scoped_matching_replaces_the_global_selection_and_keeps_its_path():
    scoped = [FuzzyMatching(), ExactMatching()]
    selection = (ExactMatching(), ForDomain("org", scoped))
    scoped.clear()
    compiled = compile_capabilities(selection, _DOMAINS)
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


def test_later_rule_wins_and_a_scoped_one_beats_a_global_one():
    compiled = compile_capabilities(
        (
            PreferTypes("org.a"),
            ForDomain("org", [PreferTypes("org.b")]),
            ForDomain("org", [PreferTypes("org.c")]),
            PreferTypes(["org.e", "org.d"]),
        ),
        _DOMAINS,
    )
    geo, org = map(compiled.profile.for_domain, ("geo", "org"))
    assert geo.preferred_types == ("org.d", "org.e")
    assert geo.preference_declaration == "capabilities[3] → PreferTypes"
    assert org.preferred_types == ("org.c",)
    assert org.preference_declaration == (
        "capabilities[2] → ForDomain('org') → capabilities[0] → PreferTypes"
    )


@pytest.mark.parametrize(
    ("selection", "error"),
    [
        (
            (ForDomain("custom", [ExactMatching()]),),
            r"Unknown active domain 'custom'.*ForDomain",
        ),
        (
            (ForDomain("org", [ExactMatching()]),),
            r"ForDomain\('geo', \[DefaultMatching\(\)\]\)",
        ),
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
