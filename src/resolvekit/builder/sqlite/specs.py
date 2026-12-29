"""Data-driven INSERT spec for the four public SQLite tables.

Like ``TABLE_DIFF_SPECS`` in ``diff.py``. Each entry holds a table's default
conflict policy and frozen column list, for every INSERT to use.
"""

from __future__ import annotations

from typing import TypedDict

from resolvekit.builder.sqlite.constants import SQLITE_IDENTIFIER_RE


class _InsertSpec(TypedDict):
    conflict: str
    columns: list[str]


TABLE_INSERT_SPECS: dict[str, _InsertSpec] = {
    "entities": {
        "conflict": "REPLACE",
        "columns": [
            "entity_id",
            "entity_type",
            "canonical_name",
            "canonical_name_norm",
            "valid_from",
            "valid_until",
            "attrs_json",
        ],
    },
    "names": {
        "conflict": "IGNORE",
        "columns": [
            "entity_id",
            "name_kind",
            "value",
            "value_norm",
            "lang",
            "script",
            "is_preferred",
        ],
    },
    "codes": {
        "conflict": "REPLACE",
        "columns": [
            "entity_id",
            "system",
            "value",
            "value_norm",
        ],
    },
    "relations": {
        "conflict": "IGNORE",
        "columns": [
            "entity_id",
            "relation_type",
            "target_id",
            "valid_from",
            "valid_until",
        ],
    },
}

_VALID_CONFLICTS = {"REPLACE", "IGNORE"}


def insert_prefix(table: str, *, conflict: str | None = None) -> str:
    """Return ``INSERT OR <conflict> INTO <table>(<cols>)`` with validated identifiers.

    ``table`` must be a key in ``TABLE_INSERT_SPECS``.  ``conflict`` overrides
    the table's default when supplied; it must be one of ``"REPLACE"`` or
    ``"IGNORE"``.  Identifiers are validated against ``SQLITE_IDENTIFIER_RE``.
    Only hardcoded spec values reach the SQL string.
    """
    spec = TABLE_INSERT_SPECS.get(table)
    if spec is None:
        raise ValueError(f"Unknown table: {table!r}")

    resolved_conflict = conflict if conflict is not None else spec["conflict"]
    if resolved_conflict not in _VALID_CONFLICTS:
        raise ValueError(
            f"conflict must be one of {_VALID_CONFLICTS!r}, got {resolved_conflict!r}"
        )

    if SQLITE_IDENTIFIER_RE.fullmatch(table) is None:
        raise ValueError(f"Invalid SQL identifier: {table!r}")

    validated_cols: list[str] = []
    for col in spec["columns"]:
        if SQLITE_IDENTIFIER_RE.fullmatch(col) is None:
            raise ValueError(f"Invalid SQL identifier: {col!r}")
        validated_cols.append(f'"{col}"')

    cols_sql = ", ".join(validated_cols)
    return f'INSERT OR {resolved_conflict} INTO "{table}"({cols_sql})'
