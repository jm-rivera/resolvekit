"""A selection compiles to one plan and profile for each domain."""

from itertools import combinations, permutations

import pytest

from resolvekit.capabilities import (
    Capability,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FullTextSearch,
    FuzzyMatching,
    PreferTypes,
)
from resolvekit.capabilities._compiler import (
    DomainAvailability,
    compile_capabilities,
    freeze_capabilities,
)

_FAMILIES = (ExactMatching(), FullTextSearch(), FuzzyMatching())
_CUSTOM = {"custom": DomainAvailability(code_systems_complete=True)}


@pytest.mark.parametrize(
    "families",
    [
        subset
        for size in range(1, len(_FAMILIES) + 1)
        for subset in combinations(_FAMILIES, size)
    ],
)
def test_the_order_of_the_methods_does_not_count(families):
    compiled = [compile_capabilities(p, _CUSTOM) for p in permutations(families)]
    assert len({c.identity for c in compiled}) == 1
    profile = compiled[0].profile.for_domain("custom")
    assert [
        profile.exact_matching.enabled,
        profile.full_text_search.enabled,
        profile.fuzzy_retrieval.enabled,
    ] == [family in families for family in _FAMILIES]


def test_default_recipe_is_equivalent_to_explicit_families():
    compiled = compile_capabilities((DefaultMatching(),), _CUSTOM)
    assert compiled.identity == compile_capabilities(_FAMILIES, _CUSTOM).identity
    profile = compiled.profile.for_domain("custom")
    assert profile.fuzzy_retrieval.enabled
    assert (
        profile.fuzzy_retrieval.declaration
        == "capabilities[0] → DefaultMatching → FuzzyMatching"
    )
    assert profile.score_basis == "agreement"


def test_available_behaviors_and_frozen_input_are_separate():
    original = [ExactMatching()]
    selection = freeze_capabilities(original)
    original.clear()
    compiled = compile_capabilities(selection, _CUSTOM)
    profile = compiled.profile.for_domain("custom")
    assert profile.full_text_search.supported
    assert profile.full_text_search.availability == "available"
    assert not profile.full_text_search.enabled
    assert profile.code_systems_complete


def test_type_cannot_be_set_from_python():
    for build in (
        lambda: ExactMatching("fuzzy_matching"),
        lambda: ExactMatching(type="fuzzy_matching"),
        lambda: PreferTypes("fund", "fuzzy_matching"),
    ):
        with pytest.raises(TypeError):
            build()


@pytest.mark.parametrize(
    "value", [None, "exact", [True], {ExactMatching()}, iter([ExactMatching()])]
)
def test_invalid_selections(value):
    with pytest.raises(TypeError, match="Capability"):
        freeze_capabilities(value)


def test_compile_errors_explain_domain_and_conflicts():
    with pytest.raises(
        ValueError,
        match=r"custom.*duplicate ExactMatching.*capabilities\[0\].*DefaultMatching.*capabilities\[1\]",
    ):
        compile_capabilities((DefaultMatching(), ExactMatching()), _CUSTOM)
    with pytest.raises(TypeError, match=r"Unsupported capability at capabilities\[0\]"):
        compile_capabilities((Capability(),), _CUSTOM)
    with pytest.raises(ValueError, match="DefaultMatching"):
        compile_capabilities((), _CUSTOM)


@pytest.mark.parametrize(
    "rules",
    [
        (PreferTypes("fund"),),
        (ForDomain("custom", [PreferTypes("fund")]),),
    ],
)
def test_rules_without_a_method_imply_the_default(rules):
    compiled = compile_capabilities(rules, _CUSTOM)
    explicit = compile_capabilities((DefaultMatching(), *rules), _CUSTOM)
    assert compiled.identity == explicit.identity
    profile = compiled.profile.for_domain("custom")
    assert profile.exact_matching.enabled
    assert profile.exact_matching.declaration == (
        "DefaultMatching (implied) → ExactMatching"
    )


def test_preference_joins_the_identity_only_when_set():
    families = ("exact_matching", "full_text_search", "fuzzy_matching")
    plain = compile_capabilities((DefaultMatching(),), _CUSTOM)
    assert plain.identity == (("custom", families),)
    preferring, reordered = (
        compile_capabilities((DefaultMatching(), PreferTypes(types)), _CUSTOM)
        for types in (["fund", "company"], ["company", "fund"])
    )
    assert preferring.identity == reordered.identity != plain.identity


@pytest.mark.parametrize(
    ("value", "error"),
    [([], ValueError), (" ", ValueError), ([1], TypeError), (3, TypeError)],
)
def test_invalid_preferred_types(value, error):
    with pytest.raises(error, match="PreferTypes"):
        PreferTypes(value)


def test_pack_owned_matching_accepts_a_preference():
    opaque = {"products": DomainAvailability(supports_selection=False)}
    compiled = compile_capabilities((DefaultMatching(), PreferTypes("item")), opaque)
    assert compiled.plans["products"].opaque_default
    assert compiled.plans["products"].preferred_types == ("item",)
    with pytest.raises(ValueError, match="supports only DefaultMatching"):
        compile_capabilities((ExactMatching(),), opaque)
    mixed = compile_capabilities(
        (ExactMatching(), ForDomain("products", [DefaultMatching()])),
        _CUSTOM | opaque,
    )
    assert mixed.plans["products"].opaque_default
    assert not mixed.plans["custom"].includes(FuzzyMatching)
