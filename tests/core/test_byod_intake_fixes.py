"""BYOD intake and build: mapped name columns and repeated explicit-ID mints."""

from __future__ import annotations

from pathlib import Path

import pytest

from resolvekit.core.api.resolver import Resolver
from resolvekit.core.byod.intake import RecordSchema
from resolvekit.core.byod.result import AugmentResult

from .test_byod_integration import _write_geo_base


@pytest.mark.parametrize("link_on", [None, ["name"], ["iso3"]])
def test_missing_mapped_name_column_raises(link_on: list[str] | None) -> None:
    rows = [{"country": "France", "iso3": "FRA"}]
    with pytest.raises(ValueError, match="'cuontry' not found"):
        RecordSchema.resolve(
            rows, name="name", columns={"name": "cuontry"}, link_on=link_on
        )


def test_augment_missing_mapped_name_column_raises(tmp_path: Path) -> None:
    r0 = Resolver.from_datapacks(
        datapack_paths=[_write_geo_base(tmp_path)], domains=["geo"]
    )
    with pytest.raises(ValueError, match="'cuontry' not found"):
        r0.augment(
            [{"country": "France"}], link_on=["name"], columns={"name": "cuontry"}
        )


def _mint_repeated(tmp_path: Path, rows: list[dict[str, str]]) -> AugmentResult:
    r0 = Resolver.from_datapacks(
        datapack_paths=[_write_geo_base(tmp_path)], domains=["geo"]
    )
    return r0.augment(
        rows,
        link_on=["iso3"],
        columns={"id": "sid"},
        add_attrs="rest",
        on_miss="mint",
        namespace="custom",
        return_report=True,
        cache=False,
    )


def _attrs(report: AugmentResult, entity_id: str) -> dict[str, object]:
    record = report.resolver.entity(entity_id)
    assert record is not None
    return dict(record.attributes)


def test_repeated_explicit_id_mints_merge_attrs(tmp_path: Path) -> None:
    report = _mint_repeated(
        tmp_path,
        [
            {"sid": "x", "iso3": "ZZZ", "name": "Widget", "price": "3"},
            {"sid": "x", "iso3": "ZZZ", "name": "Widget", "colour": "red"},
        ],
    )
    assert _attrs(report, "custom/x") == {"price": "3", "colour": "red"}


def test_repeated_explicit_id_mints_keep_first_value(tmp_path: Path) -> None:
    report = _mint_repeated(
        tmp_path,
        [
            {"sid": "x", "iso3": "ZZZ", "name": "Widget", "price": "3"},
            {"sid": "x", "iso3": "ZZZ", "name": "Widget", "price": "5"},
        ],
    )
    assert _attrs(report, "custom/x") == {"price": "3"}


def test_alias_only_mint_takes_first_non_empty_alias(tmp_path: Path) -> None:
    r0 = Resolver.from_datapacks(
        datapack_paths=[_write_geo_base(tmp_path)], domains=["geo"]
    )
    report = r0.augment(
        [{"iso3": "ZZZ", "short": "", "long": "Zedonia Republic", "alt": "Zed"}],
        link_on=["iso3"],
        add_aliases=["short", "long", "alt"],
        on_miss="mint",
        namespace="custom",
        return_report=True,
        cache=False,
    )
    assert report.minted == 1
    entity_id = report.resolver.resolve_id("Zedonia Republic")
    assert entity_id is not None
    record = report.resolver.entity(entity_id)
    assert record is not None
    assert record.canonical_name == "Zedonia Republic"
