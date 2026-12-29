"""Matcher selection compiles once and preserves the pack's source order."""

from itertools import combinations, permutations

import pytest

from resolvekit.capabilities import (
    Capability,
    ConfidenceThreshold,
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
from resolvekit.core.engine.decision import ThresholdDecisionPolicy
from resolvekit.packs.custom import GenericPack

_FAMILIES = (
    (ExactMatching(), ("custom_exact_code", "custom_exact_name")),
    (FullTextSearch(), ("custom_fts",)),
    (
        FuzzyMatching(),
        ("custom_folded_exact_name", "custom_fuzzy_retrieval", "custom_fuzzy"),
    ),
)
_FAMILY_SUBSETS = [
    subset
    for size in range(1, len(_FAMILIES) + 1)
    for subset in combinations(_FAMILIES, size)
]
_CUSTOM = {"custom": DomainAvailability(fts="available", code_systems_complete=True)}


@pytest.mark.parametrize("families", _FAMILY_SUBSETS)
@pytest.mark.parametrize("threshold", [None, 0.0, 0.91])
def test_custom_source_families(families, threshold):
    capabilities = tuple(matching for matching, _ in families)
    if threshold is not None:
        capabilities = (*capabilities, ConfidenceThreshold(threshold))
    expected_names = [name for _, names in families for name in names]
    identity = compile_capabilities(capabilities, _CUSTOM).identity
    for permutation in permutations(capabilities):
        compiled = compile_capabilities(permutation, _CUSTOM)
        pack = GenericPack(plan=compiled.plans["custom"])
        assert [source.name for source in pack.sources] == expected_names
        assert pack.decision_policy is not None
        assert isinstance(pack.decision_policy, ThresholdDecisionPolicy)
        assert pack.decision_policy.confidence_threshold == (
            0.7 if threshold is None else threshold
        )
        assert compiled.identity == identity


def test_default_recipe_is_equivalent_to_explicit_families():
    compiled = compile_capabilities((DefaultMatching(),), _CUSTOM)
    assert (
        compiled.identity
        == compile_capabilities(
            tuple(matcher for matcher, _ in _FAMILIES), _CUSTOM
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
    assert profile.confidence_threshold == 0.7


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


@pytest.mark.parametrize(
    "value", [True, False, None, "0.9", float("nan"), float("inf"), -0.01, 1.01]
)
def test_invalid_thresholds(value):
    with pytest.raises(ValueError, match="finite real number"):
        ConfidenceThreshold(value)


def test_type_cannot_be_set_from_python():
    assert repr(ConfidenceThreshold(1)) == "ConfidenceThreshold(value=1.0)"
    for build in (
        lambda: ExactMatching("fuzzy_matching"),
        lambda: ExactMatching(type="fuzzy_matching"),
        lambda: ConfidenceThreshold(1, "fuzzy_matching"),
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
    with pytest.raises(ValueError, match=r"custom.*no candidate generator"):
        compile_capabilities((), _CUSTOM)


@pytest.mark.parametrize(
    "rules",
    [
        (ConfidenceThreshold(0.8),),
        (PreferTypes("fund"),),
        (ForDomain("custom", [PreferTypes("fund")]), ConfidenceThreshold(0.8)),
    ],
)
def test_rules_without_a_matcher_imply_the_default(rules):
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
    assert plain.identity == (("custom", families, None),)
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


def test_pack_owned_matching_accepts_one_threshold():
    opaque = {"products": DomainAvailability(supports_selection=False)}
    compiled = compile_capabilities(
        (DefaultMatching(), ConfidenceThreshold(0.8), PreferTypes("item")), opaque
    )
    assert compiled.plans["products"].opaque_default
    assert compiled.plans["products"].threshold == 0.8
    assert compiled.plans["products"].preferred_types == ("item",)
    with pytest.raises(ValueError, match="supports only DefaultMatching"):
        compile_capabilities((ExactMatching(), ConfidenceThreshold(0.8)), opaque)
    mixed = compile_capabilities(
        (ExactMatching(), ForDomain("products", [DefaultMatching()])),
        _CUSTOM | opaque,
    )
    assert mixed.plans["products"].opaque_default
    assert not mixed.plans["custom"].includes(FuzzyMatching)


def test_integer_and_float_thresholds_share_an_identity():
    whole, real = (
        compile_capabilities((DefaultMatching(), ConfidenceThreshold(value)), _CUSTOM)
        for value in (1, 1.0)
    )
    assert repr(whole.identity) == repr(real.identity)
