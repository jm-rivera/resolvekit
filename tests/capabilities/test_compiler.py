"""A selection compiles once and preserves the pack's source order."""

from itertools import combinations, permutations

import pytest

from resolvekit._core.engine.decision import ThresholdDecisionPolicy
from resolvekit._packs.custom import GenericPack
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

_FAMILIES = (
    (ExactMatching(), ("custom_exact_code", "custom_exact_name")),
    (FullTextSearch(), ("custom_fts",)),
    (
        FuzzyMatching(),
        ("custom_folded_exact_name", "custom_fuzzy_retrieval", "custom_fuzzy"),
    ),
)
_SOURCE_ORDER = (
    "custom_exact_code",
    "custom_exact_name",
    "custom_folded_exact_name",
    "custom_fts",
    "custom_fuzzy_retrieval",
    "custom_fuzzy",
)
_FAMILY_SUBSETS = [
    subset
    for size in range(1, len(_FAMILIES) + 1)
    for subset in combinations(_FAMILIES, size)
]
_CUSTOM = {"custom": DomainAvailability(fts="available", code_systems_complete=True)}


@pytest.mark.parametrize("families", _FAMILY_SUBSETS)
def test_custom_source_families(families):
    capabilities = tuple(matching for matching, _ in families)
    selected = {name for _, names in families for name in names}
    expected_names = [name for name in _SOURCE_ORDER if name in selected]
    identity = compile_capabilities(capabilities, _CUSTOM).identity
    for permutation in permutations(capabilities):
        compiled = compile_capabilities(permutation, _CUSTOM)
        pack = GenericPack(plan=compiled.plans["custom"])
        assert [source.name for source in pack.sources] == expected_names
        assert pack.decision_policy is not None
        assert isinstance(pack.decision_policy, ThresholdDecisionPolicy)
        assert pack.decision_policy.score_threshold == 0.7
        assert compiled.identity == identity


def test_default_recipe_is_equivalent_to_explicit_families():
    compiled = compile_capabilities((DefaultMatching(),), _CUSTOM)
    assert (
        compiled.identity
        == compile_capabilities(
            tuple(method for method, _ in _FAMILIES), _CUSTOM
        ).identity
    )
    pack = GenericPack(plan=compiled.plans["custom"])
    another = GenericPack(plan=compiled.plans["custom"])
    assert [source.name for source in pack.sources] == [
        source.name for source in GenericPack().sources
    ]
    assert all(a is not b for a, b in zip(pack.sources, another.sources, strict=True))
    assert pack.decision_policy is not another.decision_policy
    profile = compiled.profile_for({"custom": pack}).for_domain("custom")
    assert profile.fuzzy_retrieval.enabled
    assert profile.fuzzy_retrieval.availability == "conditional"
    assert (
        profile.fuzzy_retrieval.declaration
        == "capabilities[0] → DefaultMatching → FuzzyMatching"
    )
    assert "25,000" in (profile.fuzzy_retrieval.reason or "")
    assert profile.score_basis == "heuristic score"
    assert profile.threshold == 0.7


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


def test_missing_fulltext_index_removes_a_generator():
    domains = {"custom": DomainAvailability(fts="unavailable")}
    with pytest.raises(
        ValueError, match=r"custom.*no candidate generator.*Full-text index missing"
    ):
        compile_capabilities((FullTextSearch(),), domains)
    profile = compile_capabilities((DefaultMatching(),), domains).profile.for_domain(
        "custom"
    )
    assert not profile.full_text_search.enabled
    assert profile.full_text_search.availability == "unavailable"
    assert profile.full_text_search.reason == "Full-text index is missing"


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
