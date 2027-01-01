"""Tests of inexact matching over the user's own records."""

from __future__ import annotations

import csv
import statistics
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from resolvekit import Resolver
from resolvekit._core.model import ReasonCode, ResolutionStatus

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

    def test_code_only_not_displaced(self, resolver: Resolver) -> None:
        """'AWT' resolves by exact code at 0.9 or more."""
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

    def test_perf_code_only_residual(self, resolver: Resolver) -> None:
        """Median 'AWT' resolve time stays under 5 ms on the two-record pack."""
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


@pytest.fixture(scope="module")
def register() -> Iterator[Resolver]:
    names = [
        "Kibera School",
        "Ruiru Hospital",
        "Mbagathi Road Clinic",
        "St Mary's",
        "Westgate School",
        "Vitamin C",
        "Ward A Clinic",
        "Block I",
        "Ward A and B Annex",
        "Phase 5 Office",
        "Hospital Pedro y Pablo",
        "St Louis School",
        "Mount Elgon Department Clinic",
        "Mt Kenya Clinic",
    ]
    with Resolver.from_records([{"name": name} for name in names], name="name") as own:
        yield own


@pytest.mark.parametrize(
    ("text", "nearest", "reason"),
    [
        ("Kibera Girls School", "Kibera School", "PARTIAL_NAME"),
        ("East Ruiru Hospital", "Ruiru Hospital", "PARTIAL_NAME"),
        ("Ruiru Hospital South", "Ruiru Hospital", "PARTIAL_NAME"),
        ("Ruiru Hospital, Nairobi", "Ruiru Hospital", "PARTIAL_NAME"),
        # Each word of the name counts once.
        ("West Westgate School", "Westgate School", "PARTIAL_NAME"),
        ("Westgate School A", "Westgate School", "PARTIAL_NAME"),
        # Two of three letters are other ones.
        ("Mbagathi Rat Clinic", "Mbagathi Road Clinic", "PARTIAL_NAME"),
        ("Vitamin A", "Vitamin C", "PARTIAL_NAME"),
        ("Ward E Clinic", "Ward A Clinic", "PARTIAL_NAME"),
        ("Ward II Clinic", "Ward A Clinic", "OTHER_NUMBER"),
        # "I" is a number, and "E" is an "and" in some languages.
        ("Block E", "Block I", "OTHER_NUMBER"),
        ("Ruiru Hospital I", "Ruiru Hospital", "OTHER_NUMBER"),
        ("Ruiru Hospital II", "Ruiru Hospital", "OTHER_NUMBER"),
        ("Ward E Annex", "Ward A and B Annex", "PARTIAL_NAME"),
        # "E" is "and" only for an "and" in the name.
        ("Kibera E School", "Kibera School", "PARTIAL_NAME"),
    ],
)
def test_a_name_with_another_word_is_another_record(
    register: Resolver, text: str, nearest: str, reason: str, tmp_path: Path
) -> None:
    result = register.resolve(text)
    assert result.status is ResolutionStatus.NO_MATCH
    assert result.reasons == (ReasonCode[reason],)
    assert result.candidates[0].canonical_name == nearest
    assert register.bulk([text], to="name", on_no_match="null") == [None]
    register.bulk([text]).to_review(tmp_path / "review.csv")
    with (tmp_path / "review.csv").open(encoding="utf-8-sig") as file:
        [row] = csv.DictReader(file)
    assert row["match_reason"] == ReasonCode[reason]


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Kibeira Scool", "Kibera School"),
        ("The Kibera School Ltd", "Kibera School"),
        ("Mbagathi Roadclinic", "Mbagathi Road Clinic"),
        ("Mbagathi-Road Clinik", "Mbagathi Road Clinic"),
        ("Ruiru Hospital (RH)", "Ruiru Hospital"),
        ("Ward A Clnic", "Ward A Clinic"),
        ("Hospital Pedro et Pablo", "Hospital Pedro y Pablo"),
        ("S Louis Schol", "St Louis School"),
        ("Saint Louis School", "St Louis School"),
        ("Saint Marys", "St Mary's"),
        ("Mt. Elgon Dept Clinik", "Mount Elgon Department Clinic"),
        ("Mount Kenya Clinik", "Mt Kenya Clinic"),
        ("Phase V Ofice", "Phase 5 Office"),
    ],
)
def test_words_of_the_name_still_match(
    register: Resolver, text: str, name: str
) -> None:
    assert register.resolve(text, to="name") == name
