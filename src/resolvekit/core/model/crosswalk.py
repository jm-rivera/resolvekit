"""Crosswalk value-object for bulk() short-circuit resolution.

A ``Crosswalk`` is an immutable map from value to entity ID. Values that match it
when passed as ``crosswalk=`` to ``bulk()`` skip name resolution, including code
detection, ``on_ambiguous``, ``not_found`` and ``from_system``. ``IGNORE`` entries
give ``None`` whatever ``to=`` asks for.
"""

from __future__ import annotations

import copy
import csv
from dataclasses import dataclass
from pathlib import Path

# Returned by Crosswalk._get for an absent value, because None means IGNORE.
_MISSING: object = object()


class _Ignore:
    """Singleton sentinel: a crosswalk entry that maps a value to null output.

    Pass ``IGNORE`` (the module-level instance) as a dict value to
    ``Crosswalk.from_dict`` to mark a value as intentionally unmappable.
    """

    __slots__ = ()

    def __repr__(self) -> str:
        return "rk.IGNORE"


# Re-exported as rk.IGNORE.
IGNORE: _Ignore = _Ignore()


_COLUMNS = ("value", "action", "entity_id")
_MAP = "map"
_IGNORE = "ignore"

# Files without an ``action`` column mark an ignored value in ``entity_id``.
_IGNORE_TOKEN = "IGNORE"


@dataclass(frozen=True, slots=True)
class Crosswalk:
    """A map from value to entity ID that bypasses ``bulk()`` resolution.

    Build one with ``from_dict`` or ``from_csv``. It is not hashable.

    Attributes:
        strict: If True, ``bulk()`` raises ``CrosswalkError`` when a mapped
            entity ID is not in the loaded data. If False, such values follow
            the ``not_found`` policy.
    """

    _mapping: dict[str, str | None]
    strict: bool = True

    @classmethod
    def from_dict(
        cls,
        mapping: dict[str, str | _Ignore | None],  # type: ignore[type-arg]
        *,
        strict: bool = True,
    ) -> Crosswalk:
        """Build a ``Crosswalk`` from a plain dict.

        Args:
            mapping: ``{value: entity_id | IGNORE | None}``. ``IGNORE`` and
                ``None`` both ignore the value.
            strict: Whether ``bulk()`` raises on an entity ID it does not have.
        """
        internal: dict[str, str | None] = {}
        for value, eid in mapping.items():
            if eid is None or isinstance(eid, _Ignore):
                internal[value] = None
            else:
                internal[value] = eid
        return cls(_mapping=copy.deepcopy(internal), strict=strict)

    @classmethod
    def from_csv(cls, path: str | Path, *, strict: bool = True) -> Crosswalk:
        """Load a ``Crosswalk`` from a CSV file, such as one ``to_csv`` wrote.

        The CSV has the columns ``value``, ``action`` and ``entity_id``. The
        action ``map`` maps the value to ``entity_id``, which is read literally.
        The action ``ignore`` ignores the value. Other columns are not read.

        In a file without an ``action`` column, ``IGNORE`` or an empty cell in
        ``entity_id`` ignores the value, and spaces around an ID are removed.

        Args:
            path: UTF-8 file to read.
            strict: Whether ``bulk()`` raises on an entity ID it does not have.

        Raises:
            ValueError: A required column is missing, a ``value`` appears twice,
                or a row's action is unknown or contradicts its ``entity_id``.
        """
        path = Path(path)
        internal: dict[str, str | None] = {}
        with path.open(newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            if reader.fieldnames is None or not {
                "value",
                "entity_id",
            }.issubset(set(reader.fieldnames)):
                got = list(reader.fieldnames) if reader.fieldnames else []
                raise ValueError(
                    f"crosswalk CSV must have columns 'value','entity_id'; got {got}"
                )
            read = _decision if "action" in reader.fieldnames else _legacy_decision
            for row in reader:
                value = row["value"]
                if value in internal:
                    raise ValueError(f"crosswalk CSV has duplicate value {value!r}")
                internal[value] = read(row)
        return cls(_mapping=internal, strict=strict)

    def to_csv(self, path: str | Path) -> None:
        """Write the crosswalk to a CSV file.

        The file has the columns ``value``, ``action`` and ``entity_id``. The
        action is ``map``, or ``ignore`` with an empty ``entity_id``. ``from_csv``
        reads it back unchanged.

        Args:
            path: UTF-8 file to create or overwrite.
        """
        path = Path(path)
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=_COLUMNS)
            writer.writeheader()
            for value, eid in self._mapping.items():
                writer.writerow(
                    {
                        "value": value,
                        "action": _IGNORE if eid is None else _MAP,
                        "entity_id": eid or "",
                    }
                )

    def __len__(self) -> int:
        """Return the number of entries in the crosswalk."""
        return len(self._mapping)

    def __contains__(self, value: object) -> bool:
        """Return ``True`` when *value* is a key in the crosswalk."""
        return value in self._mapping

    def _get(self, value: str) -> str | None | object:
        """Return the entity ID, None for IGNORE, or ``_MISSING``."""
        if value not in self._mapping:
            return _MISSING
        return self._mapping[value]


def _decision(row: dict[str, str]) -> str | None:
    """Return the entity-id of a CSV row, or None for an ignored value."""
    action, entity_id = row["action"], row["entity_id"]
    # DictReader puts the cells beyond the header under None.
    if None in row:
        raise ValueError(
            f"crosswalk CSV row for {row['value']!r} has too many cells. "
            "Quote a cell that holds a comma"
        )
    if action == _MAP and entity_id:
        return entity_id
    if action == _IGNORE and not entity_id:
        return None
    raise ValueError(
        f"crosswalk CSV row for {row['value']!r} needs the action {_MAP!r} with an "
        f"entity_id, or {_IGNORE!r} without one. Got {action!r} and {entity_id!r}"
    )


def _legacy_decision(row: dict[str, str]) -> str | None:
    entity_id = row["entity_id"].strip()
    return None if entity_id in ("", _IGNORE_TOKEN) else entity_id
