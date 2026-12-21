"""Public composition journeys on a private BYOD catalogue."""

import json
import shutil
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


def test_exact_only_skips_custom_name_counts(monkeypatch):
    from resolvekit.core.store.sqlite import SQLiteEntityStore

    def unexpected(*args):
        pytest.fail("disabled retrieval counted names")

    monkeypatch.setattr(SQLiteEntityStore, "bounded_suggest_name_count", unexpected)
    monkeypatch.setattr(SQLiteEntityStore, "iter_suggest_names", unexpected)
    with catalogue(capabilities=[ExactMatching()]) as resolver:
        profile = resolver.profile.for_domain("custom")
        assert not profile.fuzzy_retrieval.enabled
        assert resolver.resolve_id("Aster Marine") == "company/A17"
        with resolver.augment(
            [{"reg": "777", "alias": "Trawler"}],
            link_on=["reg"],
            add_aliases="alias",
            cache=False,
        ) as child:
            assert child.resolve_id("Trawler") == "company/A17"


@pytest.mark.parametrize("count", [0, 25_001])
def test_unavailable_generation_keeps_reranking(monkeypatch, count):
    from resolvekit.core.store.sqlite import SQLiteEntityStore

    def unexpected(*args, **kwargs):
        pytest.fail("unavailable retrieval read the full name stream")

    monkeypatch.setattr(
        SQLiteEntityStore, "bounded_suggest_name_count", lambda self, limit: count
    )
    monkeypatch.setattr(SQLiteEntityStore, "iter_suggest_names", unexpected)
    with catalogue() as resolver:
        profile = resolver.profile.for_domain("custom")
        assert not profile.fuzzy_retrieval.enabled
        assert profile.fuzzy_reranking.enabled
        assert resolver.resolve_id("noplausibleresult") is None
        assert resolver.resolve_id("Astar Marine") is None
        assert resolver.resolve_id("Marine") == "company/A17"


def test_auto_suggestions_stop_early_and_forced_suggestions_still_run(monkeypatch):
    from resolvekit.core.engine import suggest_rank
    from resolvekit.core.store.sqlite import SQLiteEntityStore

    read = SQLiteEntityStore.iter_suggest_names
    streams = []

    def counted(self, **kwargs):
        n = 0
        try:
            for row in read(self, **kwargs):
                n += 1
                yield row
        finally:
            streams.append(n)

    monkeypatch.setattr(suggest_rank, "FUZZY_AUTO_MAX_NAMES", 1)
    monkeypatch.setattr(SQLiteEntityStore, "iter_suggest_names", counted)
    with catalogue(capabilities=[ExactMatching()]) as resolver:
        entity_type = resolver.entity("company/A17").entity_type
        # Only an explicit "always" may request an uncapped scan.
        assert not resolver.suggest("Astar Marine", fuzzy="typo")
        for scope in (None, entity_type):
            for _ in range(2):
                assert not resolver.suggest(
                    "Astar Marine", fuzzy="auto", entity_type=scope
                )
            assert (
                resolver.suggest("Astar Marine", fuzzy="always", entity_type=scope)[
                    0
                ].entity_id
                == "company/A17"
            )
            assert not resolver.suggest("Astar Marine", fuzzy="auto", entity_type=scope)
        assert streams == [2, 4, 2, 4]


@pytest.mark.parametrize("subclassed", [False, True])
def test_registered_pack_on_another_domain(monkeypatch, tmp_path, subclassed):
    from resolvekit.core import registry
    from resolvekit.packs.custom import GenericPack

    class ProductPack(GenericPack):
        """A subclass owns its matching, so only a threshold can be declared."""

        def __init__(self):
            super().__init__()

    registry._ensure_builtin_factories()
    monkeypatch.setitem(
        registry._pack_factories, "products", ProductPack if subclassed else GenericPack
    )
    matching_and_threshold = [
        DefaultMatching() if subclassed else ExactMatching(),
        ConfidenceThreshold(0.8),
    ]
    with catalogue() as records:
        pack = shutil.copytree(records._selection.bases[0].load_path, tmp_path / "pack")
    metadata = json.loads((pack / "metadata.json").read_text())
    metadata["domain_pack_id"] = "products"
    (pack / "metadata.json").write_text(json.dumps(metadata))
    with Resolver.from_datapacks(datapack_paths=[pack], warm=False) as resolver:
        candidate = resolver.variant(capabilities=matching_and_threshold)
    with candidate:
        profile = candidate.profile.for_domain("products")
        assert profile.confidence_threshold == 0.8
        assert candidate.resolve_id("Aster Marine") == "company/A17"
        with candidate.variant(capabilities=candidate.capabilities) as again:
            assert again.capabilities == candidate.capabilities

    if subclassed:
        # A pack with its own policy type cannot honour a threshold. Declaring
        # one fails, while confidence_threshold= keeps its warning.
        monkeypatch.setattr(ProductPack, "decision_policy", object())
        with pytest.raises(ValueError, match="'products' has no decision policy"):
            Resolver.from_datapacks(
                datapack_paths=[pack], capabilities=matching_and_threshold, warm=False
            )
        with Resolver.from_datapacks(
            datapack_paths=[pack], confidence_threshold=0.8, warm=False
        ) as legacy:
            assert legacy.profile.for_domain("products").code_systems is not None
