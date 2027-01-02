"""Tests for ``ResolutionResult.__repr__``."""

from __future__ import annotations

import resolvekit
from resolvekit._core.model.result import (
    CandidateSummary,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)


def _no_match(*, candidates: list[CandidateSummary] | None = None) -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.NO_MATCH,
        query_text="Paris",
        candidates=candidates or [],
        reasons=[ReasonCode.NO_CANDIDATES],
    )


def test_no_match_names_the_closest_candidates() -> None:
    r = repr(
        _no_match(
            candidates=[
                CandidateSummary(entity_id="city/paris-fr", canonical_name="Paris"),
                CandidateSummary(entity_id="city/paris-tx"),
            ],
        )
    )
    assert r.startswith("NO_MATCH")
    assert "Paris: city/paris-fr" in r
    assert "city/paris-tx" in r
    assert "resolve(" not in r


def test_no_match_without_candidates_renders_terse_form() -> None:
    assert (
        repr(_no_match())
        == "ResolutionResult(status='no_match', reasons=['no_candidates'])"
    )


def test_an_error_gives_its_reason() -> None:
    result = ResolutionResult(
        status=ResolutionStatus.ERROR, reasons=(ReasonCode.TIMEOUT,)
    )
    assert repr(result) == "ResolutionResult(status='error', reasons=['timeout'])"


def test_resolved_repr_unchanged() -> None:
    result = ResolutionResult(
        status=ResolutionStatus.RESOLVED,
        entity_id="country/USA",
        score=0.99,
        pack_id="geo",
    )
    r = repr(result)
    assert r == (
        "ResolutionResult(status='resolved', entity_id='country/USA', "
        "score=0.99, pack_id='geo')"
    )


def test_ambiguous_repr_lists_candidates() -> None:
    result = ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS,
        query_text="Paris",
        candidates=[
            CandidateSummary(entity_id="city/paris-fr", canonical_name="Paris, France"),
            CandidateSummary(entity_id="city/paris-tx", canonical_name="Paris, TX"),
        ],
    )
    r = repr(result)
    assert r.startswith("AMBIGUOUS — candidates:")
    assert "Paris, France" in r
    assert "Paris, TX" in r
    assert "NO_MATCH" not in r


def test_repr_counts_the_entities_that_candidates_leaves_out() -> None:
    few, many = map(resolvekit.resolve, ("Congo", "Ministry of Finance"))
    assert "leaves out" not in repr(few)
    assert few.candidates_complete and not many.candidates_complete
    assert type(many).model_validate_json(many.to_json()) == many
    assert len(many.candidates) == 10
    left_out = int(repr(many).split("leaves out ")[1].split()[0])
    national = {
        record.entity_id
        for record in resolvekit.default()._runner.list_entities_by_type(
            entity_type="org.government_organization"
        )
        if "Ministry of Finance"
        in {record.canonical_name, *(n.value for n in record.names)}
    }
    assert len(national) == 10 + left_out


def test_printed_result_is_as_short_as_its_repr() -> None:
    result = resolvekit.resolve("Congo Republic", to=None)
    france = resolvekit.default().bulk(["France"])[0]
    record = resolvekit.entity("France")
    assert record is not None
    for shown in (result, *result.candidates, france, record):
        assert str(shown) == repr(shown)
        assert len(str(shown)) < 400
    assert "country/FRA" in str(france)
    assert "'France'" in str(record)
