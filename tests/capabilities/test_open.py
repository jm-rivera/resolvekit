"""Public composition journeys on a private BYOD catalogue."""

from itertools import product

import pytest

from resolvekit import Resolver
from resolvekit.capabilities import (
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    FullTextSearch,
    FuzzyMatching,
)

ROWS = [
    {"key": "A17", "name": "Aster Marine", "alias": "Aster Boats", "reg": "777"},
    {"key": "B28", "name": "Aster Tools", "alias": "Beetle", "reg": "778"},
]


def catalogue(**kwargs):
    return Resolver.from_records(
        ROWS,
        id="key",
        name="name",
        aliases="alias",
        codes=["reg"],
        namespace="company",
        cache=False,
        warm=False,
        **kwargs,
    )


def test_direct_construction_and_independent_variant():
    matching = [ExactMatching(), FullTextSearch()]
    resolver = catalogue(capabilities=matching)
    matching.clear()
    assert resolver.capabilities == (ExactMatching(), FullTextSearch())
    profile = resolver.profile.for_domain("custom")
    assert profile.code_systems == {"reg"}
    assert profile.full_text_search.enabled
    assert not profile.fuzzy_retrieval.enabled
    assert resolver.resolve_id("Astar Marine") is None
    candidate = resolver.variant(capabilities=[*resolver.capabilities, FuzzyMatching()])
    resolver.close()
    try:
        assert candidate.resolve_id("Astar Marine") == "company/A17"
    finally:
        candidate.close()
    assert not resolver._selection.bases[0].load_path.exists()
    with pytest.raises(RuntimeError, match="closed"):
        resolver.variant(capabilities=[ExactMatching()])


def test_all_family_selections_and_thresholds():
    with catalogue() as baseline:
        for exact, full_text, fuzzy in list(product([False, True], repeat=3))[1:]:
            matching = [
                family()
                for enabled, family in (
                    (exact, ExactMatching),
                    (full_text, FullTextSearch),
                    (fuzzy, FuzzyMatching),
                )
                if enabled
            ]
            for threshold in (None, 0.9, 0.91):
                rules = [] if threshold is None else [ConfidenceThreshold(threshold)]
                with baseline.variant(capabilities=[*matching, *rules]) as candidate:
                    assert candidate.resolve_id("777") == (
                        "company/A17" if exact else None
                    )
                    assert candidate.resolve_id("Astar Marine") == (
                        "company/A17" if fuzzy and threshold is None else None
                    )
                    assert candidate.resolve_id("Tester Tools") == (
                        "company/B28" if fuzzy and threshold is None else None
                    )
        assert baseline.resolve_id("Astar Marine") == "company/A17"


def test_reopen_preserves_threshold_and_aliases():
    with (
        catalogue(capabilities=[ExactMatching(), ConfidenceThreshold(0)]) as resolver,
        resolver.augment(
            [{"reg": "777", "alias": "Trawler"}],
            link_on=["reg"],
            add_aliases="alias",
            cache=False,
        ) as child,
    ):
        assert child.capabilities == resolver.capabilities
        assert child.profile.for_domain("custom").confidence_threshold == 0
        assert child.resolve_id("Trawler") == "company/A17"
        assert child.resolve_id("Astar Marine") is None


@pytest.mark.parametrize(
    "selection",
    [
        [],
        [ConfidenceThreshold(0.9)],
        [DefaultMatching(), ExactMatching()],
        [ExactMatching(), ConfidenceThreshold(0), ConfidenceThreshold(0.9)],
    ],
)
def test_bad_plan_fails_without_losing_baseline(selection):
    with catalogue() as resolver:
        with pytest.raises(ValueError):
            resolver.variant(capabilities=selection)
        assert resolver.resolve_id("Aster Boats") == "company/A17"


def test_legacy_threshold_is_not_a_second_override():
    with pytest.raises(ValueError, match="ConfidenceThreshold"):
        catalogue(confidence_threshold=None, capabilities=[ExactMatching()])
    with pytest.raises(TypeError, match="capabilities"):
        catalogue(capabilities=None)
