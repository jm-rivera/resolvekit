"""The file that ``BulkResult.to_review()`` writes for a person to fill in."""

from __future__ import annotations

import csv
import pathlib
from typing import Any

import pytest

from resolvekit._core.model.bulk_result import BulkResult
from resolvekit._core.model.query import ResolutionContext
from resolvekit._core.model.result import (
    CandidateSummary,
    MatchTier,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.capabilities import Corrections


def _make_resolved(
    query_text: str,
    entity_id: str = "country/FRA",
    iso3: str = "FRA",
    **fields: Any,
) -> ResolutionResult:
    from resolvekit._core.model.entity import CodeRecord, EntityRecord

    entity = EntityRecord(
        entity_id=entity_id,
        entity_type="geo.country",
        canonical_name=query_text,
        canonical_name_norm=query_text.lower(),
        codes=[CodeRecord(system="iso3", value=iso3, value_norm=iso3.lower())],
    )
    return ResolutionResult(
        status=ResolutionStatus.RESOLVED,
        entity_id=entity_id,
        entity=entity,
        query_text=query_text,
        reasons=[ReasonCode.EXACT_NAME_MATCH],
        **{"match_tier": MatchTier.EXACT_NAME, **fields},
    )


def _make_ambiguous(
    query_text: str, candidates: list[CandidateSummary] | None = None
) -> ResolutionResult:
    if candidates is None:
        candidates = [
            CandidateSummary(
                entity_id="country/COD",
                canonical_name="Congo",
                score=0.75,
            ),
            CandidateSummary(
                entity_id="country/COG",
                canonical_name="Congo-Brazzaville",
                score=0.72,
            ),
        ]
    return ResolutionResult(
        status=ResolutionStatus.AMBIGUOUS,
        candidates=candidates,
        query_text=query_text,
        reasons=[ReasonCode.AMBIGUOUS_LOW_GAP],
    )


def _make_no_match(query_text: str) -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.NO_MATCH,
        query_text=query_text,
        reasons=[ReasonCode.NO_CANDIDATES],
    )


def _make_bulk_result(
    source: list[ResolutionResult], values: list[Any] | None = None
) -> BulkResult:
    if values is None:
        values = [None] * len(source)
    return BulkResult(values=values, source=source, kind="list")


def test_to_review_writes_documented_columns(tmp_path: pathlib.Path) -> None:
    """Header has value,status,cand_1_id,cand_1_name,cand_1_score,...,chosen,note."""
    br = _make_bulk_result([_make_ambiguous("Congo")])
    review_path = tmp_path / "review.csv"
    br.to_review(review_path, top_n=3)

    with review_path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames is not None
        expected = [
            "value",
            "status",
            "match_tier",
            "match_reason",
            "cand_1_id",
            "cand_1_name",
            "cand_1_score",
            "cand_2_id",
            "cand_2_name",
            "cand_2_score",
            "cand_3_id",
            "cand_3_name",
            "cand_3_score",
            "chosen",
            "note",
        ]
        assert reader.fieldnames == expected

        rows = list(reader)
        assert len(rows) == 1
        assert rows[0]["value"] == "Congo"
        assert rows[0]["status"] == "ambiguous"
        assert rows[0]["match_tier"] == ""
        assert rows[0]["cand_1_id"] == "country/COD"
        assert rows[0]["cand_1_name"] == "Congo"
        assert rows[0]["chosen"] == ""
        assert rows[0]["note"] == ""


def test_to_review_candidates_from_source(tmp_path: pathlib.Path) -> None:
    cands = [
        CandidateSummary(entity_id="country/COD", canonical_name="Congo", score=0.8),
        CandidateSummary(
            entity_id="country/COG", canonical_name="Congo-Brazzaville", score=0.75
        ),
    ]
    br = _make_bulk_result([_make_ambiguous("Congo", candidates=cands)])
    review_path = tmp_path / "review.csv"
    br.to_review(review_path, top_n=2)

    with review_path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)

    assert rows[0]["cand_1_id"] == "country/COD"
    assert rows[0]["cand_1_name"] == "Congo"
    assert rows[0]["cand_2_id"] == "country/COG"
    assert rows[0]["cand_2_name"] == "Congo-Brazzaville"
    assert float(rows[0]["cand_1_score"]) == pytest.approx(0.8, abs=1e-4)


def test_to_review_dedups(tmp_path: pathlib.Path) -> None:
    br = _make_bulk_result(
        [
            _make_ambiguous("Congo"),
            _make_ambiguous("Congo"),  # duplicate
            _make_ambiguous("France"),
        ]
    )
    review_path = tmp_path / "review.csv"
    br.to_review(review_path)

    with review_path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)

    assert len(rows) == 2
    values = [r["value"] for r in rows]
    assert "Congo" in values
    assert "France" in values


def _review_rows(result: BulkResult, path: pathlib.Path, **options: Any) -> list[dict]:
    result.to_review(path, **options)
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def test_to_review_skips_exact_matches_and_lists_weaker_ones(
    tmp_path: pathlib.Path,
) -> None:
    """A weaker match is written with itself first, then the other candidates."""
    others = [
        CandidateSummary(entity_id="country/BMU", score=0.67),
        CandidateSummary(entity_id="country/FRO", score=0.74, pack_id="geo"),
    ]
    weak = {"pack_id": "geo", "match_tier": MatchTier.FUZZY, "score": 0.74}
    br = _make_bulk_result(
        [
            _make_resolved("France"),
            _make_ambiguous("Congo"),
            _make_resolved("Atlantis", "country/FRO", candidates=others, **weak),
            _make_resolved("Unlisted", "country/FRO", **weak),
        ]
    )
    rows = _review_rows(br, tmp_path / "review.csv")

    assert [row["value"] for row in rows] == ["Congo", "Atlantis", "Unlisted"]
    for row in rows[1:]:
        assert (row["status"], row["match_tier"]) == ("resolved", "fuzzy")
        assert (row["cand_1_id"], row["cand_1_name"]) == ("country/FRO", row["value"])
        assert row["cand_1_score"] == "0.7400"
    assert [row["cand_2_id"] for row in rows[1:]] == ["country/BMU", ""]
    assert rows[1]["cand_3_id"] == ""


def _group_tie(query_text: str, tier: MatchTier) -> ResolutionResult:
    """A tie broken in favour of a group, which has no tier of its own."""
    return _make_resolved(
        query_text,
        "groups/X",
        pack_id="geo",
        match_tier=None,
        candidates=[
            CandidateSummary(
                entity_id="org/X", pack_id="org", match_tier=MatchTier.EXACT_NAME
            ),
            CandidateSummary(entity_id="groups/X", pack_id="geo", match_tier=tier),
        ],
    )


@pytest.mark.parametrize(
    ("min_tier", "certain"),
    [
        ("exact", {"code", "name", "exact group"}),
        ("acronym", {"code", "name", "exact group", "acronym"}),
        ("fts", {"code", "name", "exact group", "acronym", "fts", "fts group"}),
        (
            None,
            {"code", "name", "exact group", "acronym", "fts", "fts group"}
            | {"fuzzy", "correction", "no tier"},
        ),
    ],
)
def test_every_value_that_is_not_certain_is_reviewed(
    tmp_path: pathlib.Path, min_tier: Any, certain: set[str]
) -> None:
    source = [
        _make_resolved("code", match_tier=MatchTier.EXACT_CODE),
        _make_resolved("name", match_tier=MatchTier.EXACT_NAME),
        _make_resolved("acronym", match_tier=MatchTier.ACRONYM),
        _make_resolved("fts", match_tier=MatchTier.FTS),
        _make_resolved("fuzzy", match_tier=MatchTier.FUZZY),
        _make_resolved(
            "correction", match_tier=MatchTier.EXACT_NAME, is_spelling_correction=True
        ),
        _make_resolved("no tier", match_tier=None),
        _group_tie("exact group", MatchTier.EXACT_NAME),
        _group_tie("fts group", MatchTier.FTS),
        _make_ambiguous("ambiguous"),
        _make_no_match("no match"),
    ]
    br = _make_bulk_result(source)
    options = {} if min_tier == "exact" else {"min_tier": min_tier}

    reviewed = {
        row["value"] for row in _review_rows(br, tmp_path / "review.csv", **options)
    }

    values = {row.query_text for row in source}
    assert reviewed == values - certain


def test_unknown_min_tier_is_rejected_before_the_file_is_opened(
    tmp_path: pathlib.Path,
) -> None:
    br = _make_bulk_result([_make_resolved("France")])
    bad: Any = "exactt"
    with pytest.raises(ValueError, match="min_tier="):
        br.to_review(tmp_path / "review.csv", min_tier=bad)
    assert not (tmp_path / "review.csv").exists()


def test_a_date_is_written_only_if_it_changes_the_answer(
    tmp_path: pathlib.Path,
) -> None:
    other = [CandidateSummary(entity_id="river/Congo", score=0.7)]
    rows = [
        (_make_ambiguous("Congo"), "2005-01-01"),
        (_make_ambiguous("Congo", other), "2015-01-01"),
        (_make_ambiguous("Mali"), "2005-01-01"),
        (_make_ambiguous("Mali"), "2015-01-01"),
    ]
    for row, day in rows:
        row._bind_explanation(None, context=ResolutionContext(as_of=day))
    written = _review_rows(_make_bulk_result([row for row, _ in rows]), tmp_path / "r")
    assert [(row["value"], row["context.as_of"]) for row in written] == [
        ("Congo", "2005-01-01"),
        ("Congo", "2015-01-01"),
        ("Mali", ""),
    ]


def test_to_review_zero_hard_cases_header_only(tmp_path: pathlib.Path) -> None:
    br = _make_bulk_result([_make_resolved("France"), _make_resolved("Germany")])
    review_path = tmp_path / "review.csv"
    br.to_review(review_path)

    with review_path.open(newline="", encoding="utf-8-sig") as fh:
        content = fh.read()

    lines = [ln for ln in content.splitlines() if ln]
    assert len(lines) == 1  # header only
    assert "value" in lines[0]
    assert "chosen" in lines[0]


@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
def test_to_review_updates_a_file_that_a_person_filled_in(
    tmp_path: pathlib.Path, delimiter: str
) -> None:
    path = tmp_path / "review.csv"
    first = _make_bulk_result(
        [_make_ambiguous(value) for value in ("Congo", "Côte", "Guinea", "Niger")]
    )
    rows = _review_rows(first, path)
    # Excel reads accents only with a byte order mark.
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    # Congo has a choice, Côte only an added column, and nobody filled in Guinea.
    rows[0] |= {"chosen": "country/COG", "note": "asked Marie", "cand_1_id": "old"}
    rows[0] |= {"cand_1_conf": "0.9", "reason": "a river too"}
    rows[1] |= {"cand_1_conf": "0.9", "reason": ""}
    # Released versions wrote the score as "conf".
    rows[2] |= {"match_reason": "capability_rejected", "cand_1_conf": "0.9"}
    rows = [row | {"owner; date": "" if row is rows[2] else "Ana"} for row in rows]
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, rows[0], delimiter=delimiter)
        writer.writeheader()
        writer.writerows(rows[:3])

    noted = Corrections.from_csv(path)
    assert [(row["value"], row["note"]) for row in noted.rows] == [
        ("Congo", "asked Marie")
    ]

    second = _make_bulk_result(
        [_make_ambiguous("Mali"), _make_ambiguous("Congo"), _make_resolved("Guinea")]
    )
    second.to_review(path, top_n=1)
    with path.open(newline="", encoding="utf-8-sig") as fh:
        updated = list(csv.DictReader(fh, delimiter=delimiter))
    assert [
        (row["value"], row["chosen"], row["note"], row["owner; date"])
        for row in updated
    ] == [
        ("Congo", "country/COG", "asked Marie", "Ana"),
        ("Côte", "", "", "Ana"),
        ("Mali", "", "", ""),
    ]
    # The choice keeps its place in the file, with the name that it had.
    assert updated[0]["cand_1_id"] == "country/COG"
    assert updated[0]["cand_1_name"] == "Congo-Brazzaville"
    assert updated[0]["reason"] == "a river too"
    assert "cand_1_conf" not in updated[0]
    assert "cand_2_id" not in updated[0]


@pytest.mark.parametrize(
    "text",
    [
        "country,amount\nKenya,3\n",
        "value,chosen,,\nCongo,country/COG,one,two\n",
        "value,chosen\nCongo, Republic,country/COG\n",
    ],
)
def test_a_file_that_cannot_be_read_as_a_review_is_left_as_it_is(
    tmp_path: pathlib.Path, text: str
) -> None:
    path = tmp_path / "data.csv"
    path.write_text(text, encoding="utf-8")
    result = _make_bulk_result([_make_ambiguous("Congo")])
    with pytest.raises(ValueError):
        result.to_review(path)
    assert path.read_text(encoding="utf-8") == text


def test_only_a_complete_file_replaces_the_review(tmp_path: pathlib.Path) -> None:
    target, path = tmp_path / "shared.csv", tmp_path / "review.csv"
    target.write_text("value,chosen\nCongo,country/COG\n", encoding="utf-8")
    try:
        path.symlink_to(target)
    except OSError:  # Windows allows links only to some users.
        path = target
    # A lone surrogate cannot be written as UTF-8.
    with pytest.raises(UnicodeEncodeError):
        _make_bulk_result([_make_ambiguous("\ud800")]).to_review(path)
    assert "country/COG" in target.read_text(encoding="utf-8")

    _make_bulk_result([_make_ambiguous("Mali")]).to_review(path)
    written = target.read_text(encoding="utf-8")
    assert "country/COG" in written
    assert "Mali" in written
    assert set(tmp_path.iterdir()) == {target, path}
