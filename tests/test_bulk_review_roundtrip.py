"""Tests for BulkResult.to_review() and BulkResult.to_crosswalk()."""

from __future__ import annotations

import csv
import pathlib
import warnings
from typing import Any

import pytest

from resolvekit.core.api.bulk import _bulk_dispatch
from resolvekit.core.model.bulk_result import BulkResult
from resolvekit.core.model.crosswalk import Crosswalk
from resolvekit.core.model.result import (
    CandidateSummary,
    MatchTier,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)
from resolvekit.errors import ResolvekitWarning
from tests.bulk_stub import mock_resolver


def _make_resolved(
    query_text: str,
    entity_id: str = "country/FRA",
    iso3: str = "FRA",
    **fields: Any,
) -> ResolutionResult:
    from resolvekit.core.model.entity import CodeRecord, EntityRecord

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
def test_each_value_is_either_stored_or_reviewed(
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

    with pytest.warns(ResolvekitWarning, match="to_review"):
        crosswalk = br.to_crosswalk(**options)
    reviewed = {
        row["value"] for row in _review_rows(br, tmp_path / "review.csv", **options)
    }

    values = {row.query_text for row in source}
    assert {value for value in values if value in crosswalk} == certain
    assert reviewed == values - certain


def test_unknown_min_tier_is_rejected_before_the_file_is_opened(
    tmp_path: pathlib.Path,
) -> None:
    br = _make_bulk_result([_make_resolved("France")])
    bad: Any = "exactt"
    with pytest.raises(ValueError, match="min_tier="):
        br.to_review(tmp_path / "review.csv", min_tier=bad)
    with pytest.raises(ValueError, match="min_tier="):
        br.to_crosswalk(min_tier=bad)
    assert not (tmp_path / "review.csv").exists()


def test_to_crosswalk_warns_until_every_value_has_a_decision(
    tmp_path: pathlib.Path,
) -> None:
    ignored = _make_no_match("Skipped")
    ignored._explanation_source = "crosswalk_ignore"
    failed = ResolutionResult(status=ResolutionStatus.ERROR, query_text="Failed")
    br = _make_bulk_result(
        [
            _make_resolved("France"),
            _make_resolved("Frnace", match_tier=MatchTier.FUZZY),
            _make_resolved("Frnace", match_tier=MatchTier.FUZZY),
            _make_ambiguous("Congo"),
            failed,
            ignored,
        ]
    )
    review = tmp_path / "review.csv"

    def left_out(decisions: str) -> list[str]:
        review.write_text(f"value,chosen\n{decisions}", encoding="utf-8")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            br.to_crosswalk(review)
        assert all(w.filename == __file__ for w in caught)
        return [str(w.message) for w in caught]

    [message] = left_out("Congo,\n")
    assert "3 distinct" in message
    [message] = left_out("Congo,country/COG\nFrnace,country/FRA\n")
    assert "1 distinct" in message
    decided = "Congo,country/COG\nFrnace,country/FRA\nFailed,IGNORE\n"
    assert left_out(decided) == []
    # An ignored value stays ignored in the next crosswalk.
    assert br.to_crosswalk(review)._get("Skipped") is None


def test_to_review_leaves_out_a_value_that_a_row_ignored(
    tmp_path: pathlib.Path,
) -> None:
    ignored = _make_no_match("Ruritania")
    ignored._explanation_source = "crosswalk_ignore"
    result = _make_bulk_result([ignored, _make_no_match("Ruritania")])

    with pytest.warns(ResolvekitWarning, match="1 value .*Ruritania"):
        result.to_review(tmp_path / "review.csv")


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


def test_to_crosswalk_no_review() -> None:
    br = _make_bulk_result(
        [
            _make_resolved("France", "country/FRA"),
            _make_resolved("Germany", "country/DEU"),
            _make_no_match("Ruritania"),
        ]
    )
    with pytest.warns(UserWarning, match="1 distinct"):
        cw = br.to_crosswalk()

    assert isinstance(cw, Crosswalk)
    assert len(cw) == 2
    assert "France" in cw
    assert "Germany" in cw
    assert "Ruritania" not in cw
    assert cw._get("France") == "country/FRA"
    assert cw._get("Germany") == "country/DEU"


def test_to_crosswalk_merges_auto_and_manual(tmp_path: pathlib.Path) -> None:
    br = _make_bulk_result(
        [
            _make_resolved("France", "country/FRA"),
            _make_ambiguous("Congo"),
        ]
    )

    review_path = tmp_path / "review.csv"
    br.to_review(review_path)

    rows: list[dict[str, str]] = []
    with review_path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        fieldnames = reader.fieldnames
        for row in reader:
            if row["value"] == "Congo":
                row["chosen"] = "country/COD"
            rows.append(row)

    with review_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    cw = br.to_crosswalk(review=review_path)

    assert "France" in cw
    assert "Congo" in cw
    assert cw._get("France") == "country/FRA"
    assert cw._get("Congo") == "country/COD"


def test_to_crosswalk_manual_overrides_auto(tmp_path: pathlib.Path) -> None:
    # The auto map has country/FRA for France, and the review file overrides it.
    br = _make_bulk_result([_make_resolved("France", "country/FRA")])

    review_csv = tmp_path / "review.csv"
    review_csv.write_text(
        "value,chosen\nFrance,country/DEU\n",
        encoding="utf-8",
    )

    cw = br.to_crosswalk(review=review_csv)
    assert cw._get("France") == "country/DEU"


def test_to_crosswalk_ignore_token(tmp_path: pathlib.Path) -> None:
    br = _make_bulk_result([_make_ambiguous("Ruritania")])

    review_path = tmp_path / "review.csv"
    br.to_review(review_path)

    rows: list[dict[str, str]] = []
    with review_path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        fieldnames = reader.fieldnames
        for row in reader:
            row["chosen"] = "IGNORE"
            rows.append(row)

    with review_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    cw = br.to_crosswalk(review=review_path, strict=False)
    assert "Ruritania" in cw
    # The crosswalk stores IGNORE as None
    assert cw._get("Ruritania") is None


def test_to_crosswalk_missing_columns_raises(tmp_path: pathlib.Path) -> None:
    br = _make_bulk_result([_make_resolved("France", "country/FRA")])

    bad_csv = tmp_path / "bad.csv"
    bad_csv.write_text("name,decision\nFrance,country/FRA\n", encoding="utf-8")

    with pytest.raises(ValueError, match="'value','chosen'"):
        br.to_crosswalk(review=bad_csv)


def test_review_roundtrip_e2e(tmp_path: pathlib.Path) -> None:
    """The second bulk() call resolves "Congo" from the crosswalk alone."""
    from resolvekit.core.model.entity import CodeRecord, EntityRecord

    cod_entity = EntityRecord(
        entity_id="country/COD",
        entity_type="geo.country",
        canonical_name="Congo",
        canonical_name_norm="congo",
        codes=[CodeRecord(system="iso3", value="COD", value_norm="cod")],
    )

    resolver1 = mock_resolver(
        {"Congo": _make_ambiguous("Congo")}, {"country/COD": cod_entity}
    )

    br = _bulk_dispatch(
        resolver=resolver1,
        values=["Congo"],
        to=None,
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    assert isinstance(br, BulkResult)

    review_path = tmp_path / "review.csv"
    br.to_review(review_path)

    rows: list[dict[str, str]] = []
    with review_path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        fieldnames = reader.fieldnames
        for row in reader:
            if row["value"] == "Congo":
                row["chosen"] = "country/COD"
            rows.append(row)
    with review_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    cw = br.to_crosswalk(review=review_path, strict=False)
    assert cw._get("Congo") == "country/COD"

    resolver2 = mock_resolver({}, {"country/COD": cod_entity})

    result = _bulk_dispatch(
        resolver=resolver2,
        values=["Congo"],
        to="iso3",
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
        crosswalk=cw,
    )
    assert result == ["COD"]


def test_pandas_absent_review_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    import sys

    monkeypatch.setitem(sys.modules, "pandas", None)  # type: ignore[arg-type]
    monkeypatch.setitem(sys.modules, "polars", None)  # type: ignore[arg-type]

    from resolvekit.core.model.entity import CodeRecord, EntityRecord

    fra_entity = EntityRecord(
        entity_id="country/FRA",
        entity_type="geo.country",
        canonical_name="France",
        canonical_name_norm="france",
        codes=[CodeRecord(system="iso3", value="FRA", value_norm="fra")],
    )
    fra_result = ResolutionResult(
        status=ResolutionStatus.RESOLVED,
        entity_id="country/FRA",
        entity=fra_entity,
        query_text="France",
        match_tier=MatchTier.EXACT_NAME,
        reasons=[ReasonCode.EXACT_NAME_MATCH],
    )

    resolver = mock_resolver({"France": fra_result}, {"country/FRA": fra_entity})

    br = _bulk_dispatch(
        resolver=resolver,
        values=["France"],
        to=None,
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
    )
    assert isinstance(br, BulkResult)

    review_path = tmp_path / "review.csv"
    br.to_review(review_path)

    cw = br.to_crosswalk(review=None)
    assert "France" in cw

    result = _bulk_dispatch(
        resolver=resolver,
        values=["France"],
        to="iso3",
        domain=None,
        context=None,
        from_system=None,
        on_no_match="null",
        on_error="raise",
        on_ambiguous="null",
        crosswalk=cw,
    )
    assert result == ["FRA"]


def test_review_rejects_disjoint_candidates_for_same_value(tmp_path: pathlib.Path):
    first = _make_ambiguous("Congo")
    second = _make_ambiguous("Congo", [CandidateSummary(entity_id="river/Congo")])
    combined = _make_bulk_result([first, second, _make_no_match("Atlantis")])
    review = tmp_path / "review.csv"
    with pytest.warns(ResolvekitWarning, match="1 value .*Congo"):
        combined.to_review(review)
    with review.open(encoding="utf-8-sig", newline="") as file:
        assert [row["value"] for row in csv.DictReader(file)] == ["Atlantis"]
    review.write_text("value,chosen\nCongo,country/COD\n", encoding="utf-8")
    with pytest.raises(ValueError, match="conflicting"):
        combined.to_crosswalk(review)


def test_review_requires_consistent_duplicate_choices(tmp_path: pathlib.Path):
    result = _make_bulk_result([_make_ambiguous("Congo")])
    review = tmp_path / "review.csv"
    review.write_text(
        "value,chosen\nCongo,country/COD\nCongo,IGNORE\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="Conflicting review decisions"):
        result.to_crosswalk(review, strict=False)


@pytest.mark.parametrize("delimiter", [",", ";"])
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
    rows[2] |= {"note": "capability_rejected"}
    rows = [row | {"owner; date": "" if row is rows[2] else "Ana"} for row in rows]
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, rows[0], delimiter=delimiter)
        writer.writeheader()
        writer.writerows(rows[:3])

    crosswalk = first.to_crosswalk(review=path)
    assert crosswalk == Crosswalk.from_dict({"Congo": "country/COG"})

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
    assert updated[0]["cand_1_id"] == "country/COD"
    assert "cand_2_id" not in updated[0]


@pytest.mark.parametrize(
    "text",
    [
        "country,amount\nKenya,3\n",
        "value,chosen,,\nCongo,country/COG,one,two\n",
        "value,chosen\nCongo, Republic,country/COG\n",
        "value,chosen\nCongo\n",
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
    with pytest.raises(ValueError):
        result.to_crosswalk(review=path)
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
