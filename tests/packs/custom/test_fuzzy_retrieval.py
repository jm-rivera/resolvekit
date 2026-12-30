"""End-to-end tests for CustomFuzzyRetrievalSource in the custom pack pipeline.

The tests run the full pipeline over two records, so ordering and rerank
interactions are covered.
"""

from __future__ import annotations

import statistics
import time

import pytest

from resolvekit import Resolver
from resolvekit._core.model import ResolutionStatus

_RECS = [
    {
        "id": "A2",
        "name": "Riverbend Foundation",
        "aliases": "Riverbend;RBF",
        "code": "RBF",
    },
    {
        "id": "A5",
        "name": "Andean Water Trust",
        "aliases": "AWT;Andean Water",
        "code": "AWT",
    },
]


@pytest.fixture(scope="module")
def resolver() -> Resolver:
    """Build and warm a resolver over the two-record reference pack."""
    return Resolver.from_records(
        _RECS,
        name="name",
        id="id",
        aliases="aliases",
        codes=["code"],
        warm=True,
    )


class TestCustomFuzzyRetrieval:
    def test_typo_resolves(self, resolver: Resolver) -> None:
        """Within-token typo 'Watr' must resolve to A5."""
        r = resolver.resolve("Andean Watr Trust")
        assert r.status == ResolutionStatus.RESOLVED, r
        assert r.entity_id == "custom/A5", r
        assert r.score is not None and r.score >= 0.7, r

    def test_degenerate_inputs_abstain(self, resolver: Resolver) -> None:
        for q in ["NA", "#N/A", "--", "x", "ab"]:
            r = resolver.resolve(q)
            assert r.entity_id not in {"custom/A2", "custom/A5"}, (
                f"Query {q!r} should not resolve to a real entity; got {r}"
            )

    def test_explain_says_that_a_short_text_was_skipped(
        self, resolver: Resolver
    ) -> None:
        events = resolver.resolve("a").explain(verbosity="full").trace_events
        reasons = {event["source"]: event["data"].get("reason") for event in events}
        assert reasons["custom_fts"] == "short_input"
        assert reasons["custom_fuzzy_retrieval"] == "short_input"

    def test_code_only_not_displaced(self, resolver: Resolver) -> None:
        """'AWT' resolves by exact code at 0.9 or more, above the 0.89 FUZZY cap.

        CustomFuzzyRetrievalSource still runs on this query, because the
        fuzzy-skip guard does not cover EXACT_CODE evidence.
        """
        r = resolver.resolve("AWT")
        assert r.status == ResolutionStatus.RESOLVED, r
        assert r.entity_id == "custom/A5", r
        assert r.score is not None and r.score >= 0.9, (
            f"Expected exact-code score ≥ 0.9, got {r.score}"
        )

    def test_exact_still_exact(self, resolver: Resolver) -> None:
        r = resolver.resolve("Andean Water Trust")
        assert r.status == ResolutionStatus.RESOLVED, r
        assert r.entity_id == "custom/A5", r
        assert r.score is not None and r.score >= 0.9, r

    def test_new_source_surfaces(self, resolver: Resolver) -> None:
        """``custom_fuzzy_retrieval`` is among the sources of the winner."""
        card = resolver.resolve("Andean Watr Trust").explain()
        assert card.winner is not None
        source_names = {source.name for source in card.winner.sources}
        assert "custom_fuzzy_retrieval" in source_names, (
            f"Expected 'custom_fuzzy_retrieval' in sources; saw: {source_names}"
        )

    def test_perf_code_only_residual(self, resolver: Resolver) -> None:
        """Median 'AWT' resolve time stays under 5 ms on the two-record pack.

        The fuzzy source runs on code-only queries too. With a cached name list
        and RapidFuzz's score_cutoff=70, its brute-force pass is negligible.
        """
        iterations = 500
        times: list[float] = []
        for _ in range(iterations):
            t0 = time.perf_counter()
            resolver.resolve("AWT")
            times.append(time.perf_counter() - t0)

        median_ms = statistics.median(times) * 1000
        # The ceiling is loose. It catches re-materialization or quadratic work.
        assert median_ms < 5.0, (
            f"Median resolve('AWT') latency {median_ms:.2f} ms exceeded 5 ms ceiling"
        )


def test_augment_preserves_custom_search_and_exposes_alias() -> None:
    with (
        Resolver.from_records(
            [
                {"id": "17", "name": "Copper Finch", "sku": "CF17"},
                {"id": "18", "name": "Silver Fox", "sku": "SF18"},
            ],
            name="name",
            id="id",
            codes=["sku"],
            cache=False,
            warm=False,
        ) as base,
        base.augment(
            [{"sku": "CF17", "alias": "Copper Bird"}],
            link_on=["sku"],
            add_aliases=["alias"],
            cache=False,
        ) as augmented,
    ):
        for resolver in (base, augmented):
            assert resolver.resolve("Coper Fynch").entity_id == "custom/17"
            assert [e.entity_id for e in resolver.suggest("finch", fuzzy="never")] == [
                "custom/17"
            ]
            assert [
                e.entity_id
                for e in resolver.parse("Buy Copper Finch and Silver Fox").entities
            ] == ["custom/17", "custom/18"]

        assert augmented.resolve("Copper Bird").entity_id == "custom/17"
        assert [e.entity_id for e in augmented.suggest("bird", fuzzy="never")] == [
            "custom/17"
        ]
        assert [
            e.entity_id
            for e in augmented.parse("Buy Copper Bird and Silver Fox").entities
        ] == ["custom/17", "custom/18"]
