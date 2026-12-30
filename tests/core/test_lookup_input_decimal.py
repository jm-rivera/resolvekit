"""coerce_lookup_input accepts real numbers and Decimal, except bool."""

import shutil
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from resolvekit import Resolver
from resolvekit._core.util.lookup_input import coerce_lookup_input


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (4, "4"),
        (4.0, "4"),
        (4.5, "4.5"),
        (Decimal("4"), "4"),
        (Decimal("4.0"), "4"),
        (Decimal("4.10"), "4.10"),
        (
            Decimal("0.1000000000000000055511151231257827"),
            "0.1000000000000000055511151231257827",
        ),
        (Decimal("NaN"), None),
        (Decimal("sNaN"), None),
        (np.int64(4), "4"),
        (np.float64(4.0), "4"),
        (np.float64("nan"), None),
        (np.datetime64("NaT"), None),
        (np.timedelta64("NaT"), None),
        (pd.NA, None),
        (pd.NaT, None),
        (float("inf"), "inf"),
        (Decimal("Infinity"), "Infinity"),
    ],
)
def test_numeric_scalars_coerce(value: object, expected: str | None) -> None:
    assert coerce_lookup_input(value) == expected


@pytest.mark.parametrize("value", [True, 1 + 2j, pd.Timestamp("2020-01-01")])
def test_non_real_numbers_rejected(value: object) -> None:
    with pytest.raises(TypeError):
        coerce_lookup_input(value)


def test_bulk_decimal_matches_int(geo_test_datapack: Path, tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    shutil.copytree(geo_test_datapack, pack)
    with closing(sqlite3.connect(pack / "entities.sqlite")) as conn:
        conn.execute(
            "INSERT INTO codes VALUES ('country/USA', 'iso_numeric', '840', '840')"
        )
        conn.commit()
    with Resolver.from_datapacks(datapack_paths=[pack]) as r:
        expected = r.bulk(values=[840], from_system="iso_numeric", to="iso3")
        got = r.bulk(
            values=pd.Series([Decimal("840")], dtype=object),
            from_system="iso_numeric",
            to="iso3",
        )
    assert list(got) == list(expected) == ["USA"]
