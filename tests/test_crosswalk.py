"""Tests for the Crosswalk value object and CrosswalkError."""

from __future__ import annotations

import pathlib

import pytest

from resolvekit.core.errors import CrosswalkError
from resolvekit.core.model.crosswalk import _MISSING, IGNORE, Crosswalk


def test_from_dict_basic(tmp_path: pathlib.Path) -> None:
    """Basic construction: __len__ and __contains__ reflect the mapping."""
    cw = Crosswalk.from_dict({"Congo": "country/COD", "France": "country/FRA"})
    assert len(cw) == 2
    assert "Congo" in cw
    assert "France" in cw
    assert "Germany" not in cw


def test_from_dict_ignore_sentinel() -> None:
    """IGNORE is stored as None, and the value stays in the crosswalk."""
    cw = Crosswalk.from_dict({"X": IGNORE})
    assert "X" in cw
    assert cw._get("X") is None  # internal IGNORE representation


def test_from_dict_none_is_ignore() -> None:
    cw = Crosswalk.from_dict({"X": None})
    assert "X" in cw
    assert cw._get("X") is None


def test_from_dict_deep_copy_prevents_mutation() -> None:
    mapping: dict[str, str | None] = {"Congo": "country/COD"}
    cw = Crosswalk.from_dict(mapping)
    mapping["Congo"] = "country/FRA"
    assert cw._get("Congo") == "country/COD"


def test_get_hit_returns_entity_id() -> None:
    cw = Crosswalk.from_dict({"Congo": "country/COD"})
    assert cw._get("Congo") == "country/COD"


def test_get_absent_returns_missing_sentinel() -> None:
    cw = Crosswalk.from_dict({"Congo": "country/COD"})
    result = cw._get("Germany")
    assert result is _MISSING


def test_get_ignore_returns_none() -> None:
    cw = Crosswalk.from_dict({"X": IGNORE})
    assert cw._get("X") is None


def test_to_csv_from_csv_roundtrip_identity(tmp_path: pathlib.Path) -> None:
    """to_csv then from_csv preserves _mapping and strict.

    IGNORE entries are written as the 'IGNORE' token and read back as None.
    """
    original = Crosswalk.from_dict(
        {"Congo": "country/COD", "Ruritania": IGNORE, "France": "country/FRA"},
        strict=False,
    )
    csv_path = tmp_path / "cw.csv"
    original.to_csv(csv_path)

    loaded = Crosswalk.from_csv(csv_path, strict=False)

    assert loaded._mapping == original._mapping
    assert loaded.strict is False
    assert loaded._get("Ruritania") is None
    assert loaded._get("Congo") == "country/COD"


def test_csv_keeps_every_decision_exactly(tmp_path: pathlib.Path) -> None:
    decisions = {"a": "IGNORE", "b": " co/A17 ", "c": IGNORE, " d ": "map", "e": "\n1"}
    original = Crosswalk.from_dict(decisions)
    original.to_csv(tmp_path / "cw.csv")
    assert Crosswalk.from_csv(tmp_path / "cw.csv") == original


@pytest.mark.parametrize(
    "row", ["X,,co/1", "X,map,", "X,ignore,co/1", "X,IGNORE,", "X,map,a,b"]
)
def test_from_csv_refuses_an_unclear_action(tmp_path: pathlib.Path, row: str) -> None:
    path = tmp_path / "cw.csv"
    path.write_text(f"value,action,entity_id\n{row}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="'X'"):
        Crosswalk.from_csv(path)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_from_csv_reads_files_without_actions(
    tmp_path: pathlib.Path, encoding: str
) -> None:
    path = tmp_path / "cw.csv"
    path.write_text("value,entity_id\nX,IGNORE\nY, co/1 \n", encoding=encoding)
    assert Crosswalk.from_csv(path) == Crosswalk.from_dict({"X": IGNORE, "Y": "co/1"})


def test_from_csv_empty_cell_is_ignore(tmp_path: pathlib.Path) -> None:
    csv_path = tmp_path / "cw.csv"
    csv_path.write_text("value,entity_id\nX,\n", encoding="utf-8")

    cw = Crosswalk.from_csv(csv_path)
    assert cw._get("X") is None


def test_from_csv_dup_value_raises(tmp_path: pathlib.Path) -> None:
    csv_path = tmp_path / "dup.csv"
    csv_path.write_text(
        "value,entity_id\nCongo,country/COD\nCongo,country/COG\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate value"):
        Crosswalk.from_csv(csv_path)


def test_from_csv_missing_columns_raises(tmp_path: pathlib.Path) -> None:
    csv_path = tmp_path / "bad.csv"
    csv_path.write_text("name,id\nCongo,country/COD\n", encoding="utf-8")
    with pytest.raises(ValueError, match="must have columns"):
        Crosswalk.from_csv(csv_path)


def test_from_csv_missing_value_column_raises(tmp_path: pathlib.Path) -> None:
    csv_path = tmp_path / "bad2.csv"
    csv_path.write_text("entity_id\ncountry/COD\n", encoding="utf-8")
    with pytest.raises(ValueError, match="must have columns"):
        Crosswalk.from_csv(csv_path)


def test_from_csv_extra_columns_accepted(tmp_path: pathlib.Path) -> None:
    csv_path = tmp_path / "extra.csv"
    csv_path.write_text(
        "value,entity_id,note\nCongo,country/COD,approved\n",
        encoding="utf-8",
    )
    cw = Crosswalk.from_csv(csv_path)
    assert cw._get("Congo") == "country/COD"


def test_strict_carried_on_instance_via_from_dict() -> None:
    cw = Crosswalk.from_dict({"Congo": "country/COD"}, strict=False)
    assert cw.strict is False


def test_strict_carried_on_instance_via_from_csv(tmp_path: pathlib.Path) -> None:
    csv_path = tmp_path / "cw.csv"
    csv_path.write_text("value,entity_id\nCongo,country/COD\n", encoding="utf-8")
    cw = Crosswalk.from_csv(csv_path, strict=False)
    assert cw.strict is False


def test_strict_default_is_true() -> None:
    cw = Crosswalk.from_dict({"Congo": "country/COD"})
    assert cw.strict is True


def test_crosswalk_error_lists_offenders() -> None:
    err = CrosswalkError(["country/AAA", "country/BBB"])
    assert err.offenders == ["country/AAA", "country/BBB"]


def test_crosswalk_error_message_includes_count() -> None:
    err = CrosswalkError(["a/b", "c/d"])
    assert "2 unknown entity-id(s)" in str(err)


def test_crosswalk_error_message_includes_preview() -> None:
    err = CrosswalkError(["a/b"])
    assert "'a/b'" in str(err)


def test_crosswalk_error_hint_mentions_strict_false() -> None:
    err = CrosswalkError(["a/b"])
    assert err.hint is not None
    assert "strict=False" in err.hint


def test_crosswalk_error_truncates_long_preview() -> None:
    """Preview is capped at 10 offenders regardless of list length."""
    offenders = [f"country/{i:03d}" for i in range(20)]
    err = CrosswalkError(offenders)
    assert len(err.offenders) == 20
    preview_part = str(err).split("[")[1].split("]")[0]
    # 9 commas means 10 items
    assert preview_part.count(",") <= 9


def test_crosswalk_error_is_resolver_error() -> None:
    from resolvekit.core.errors_base import ResolverError

    err = CrosswalkError(["a/b"])
    assert isinstance(err, ResolverError)
