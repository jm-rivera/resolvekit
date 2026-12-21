"""Lossless copies and canonical encodings of evaluation values."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Mapping
from datetime import date, datetime
from fractions import Fraction
from typing import Any

Scalar = bool | int | float | str | None


def _encode(value: object) -> object:  # noqa: PLR0911
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime):
        return ["datetime", value.isoformat()]
    if isinstance(value, date):
        return ["date", value.isoformat()]
    if isinstance(value, Fraction):
        return ["fraction", value.numerator, value.denominator]
    if isinstance(value, bytes):
        return ["bytes", base64.b64encode(value).decode("ascii")]
    if isinstance(value, Mapping) and all(isinstance(key, str) for key in value):
        return ["mapping", {key: _encode(value[key]) for key in sorted(value)}]
    if isinstance(value, (tuple, list, set, frozenset)):
        items = [_encode(item) for item in value]
        if isinstance(value, (set, frozenset)):
            items.sort(key=json.dumps)
        return [type(value).__name__, items]
    # pandas can retain NumPy scalars in object columns.
    if type(value).__module__.startswith("numpy") and getattr(value, "ndim", None) == 0:
        item = getattr(value, "item", None)
        if callable(item):
            return _encode(item())
    raise ValueError(f"unsupported evaluation value type {type(value).__name__!r}")


def _decode(value: Any) -> Any:  # noqa: PLR0911
    if not isinstance(value, list):
        return value
    kind, contents, *rest = value
    match kind:
        case "mapping":
            return {key: _decode(item) for key, item in contents.items()}
        case "datetime":
            return datetime.fromisoformat(contents)
        case "date":
            return date.fromisoformat(contents)
        case "fraction":
            return Fraction(contents, rest[0])
        case "bytes":
            return base64.b64decode(contents)
        case "list":
            return [_decode(item) for item in contents]
        case "tuple":
            return tuple(_decode(item) for item in contents)
        case "set":
            return {_decode(item) for item in contents}
        case "frozenset":
            return frozenset(_decode(item) for item in contents)
        case _:
            raise ValueError(f"unknown evaluation value encoding {kind!r}")


def capture(value: object) -> str:
    """Encode a value deterministically, preserving its relevant Python type."""
    return json.dumps(_encode(value), ensure_ascii=True, separators=(",", ":"))


def restore(value: str) -> Any:
    return _decode(json.loads(value))


def identity(value: object) -> str:
    return evidence_id(capture(value))


def evidence_id(evidence: str) -> str:
    return hashlib.sha256(evidence.encode("ascii")).hexdigest()


def is_missing(value: object) -> bool:
    # pd.NA and pd.NaT do not have a usable truth value.
    return (
        value is None
        or (isinstance(value, float) and value != value)  # noqa: PLR0124
        or (
            type(value).__name__ in {"NAType", "NaTType"}
            and type(value).__module__.startswith("pandas.")
        )
    )
