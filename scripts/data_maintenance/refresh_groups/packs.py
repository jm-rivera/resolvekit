"""The records in the bundled packs that a publisher's codes refer to."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from resolvekit.builder.group_snapshots import (
    DATA_ROOT,
    PACK_MODULES,
    MemberSnapshot,
)
from resolvekit.builder.source_files import SourceFileError

_NO_EXCEPTIONS: Mapping[str, str | None] = {}


@dataclass(frozen=True, slots=True)
class Packs:
    """Codes and names of the records in the bundled geographic packs.

    Attributes:
        codes: Entity ID by code system and code.
        iso3: ISO3 code by entity ID.
        names: Canonical name by entity ID.
    """

    codes: Mapping[str, Mapping[str, str]]
    iso3: Mapping[str, str]
    names: Mapping[str, str]

    def member(
        self,
        code: str,
        label: str,
        *,
        system: str = "iso3",
        exceptions: Mapping[str, str | None] = _NO_EXCEPTIONS,
    ) -> MemberSnapshot:
        """Return the member that a publisher lists under a code.

        Args:
            code: The publisher's code.
            label: The publisher's name. It is kept if it differs from ours.
            system: Code system in the packs that the code belongs to.
            exceptions: Codes that the system does not hold, with the entity ID,
                or None for a line that no pack has.

        Raises:
            SourceFileError: If the code is in neither the packs nor the exceptions.
        """
        if code in exceptions:
            entity_id = exceptions[code]
            if entity_id is None:
                return MemberSnapshot(code=code, label=label)
            iso3 = self.iso3.get(entity_id)
            own_code = None if iso3 == code else code
        else:
            entity_id = self.codes[system].get(code)
            if entity_id is None:
                raise SourceFileError(
                    [f"no pack has {label!r} under the {system} code {code!r}"]
                )
            iso3 = self.iso3.get(entity_id)
            own_code = None
        return MemberSnapshot(
            iso3=iso3,
            entity=None if iso3 else entity_id,
            code=own_code,
            label=label if label != self.names[entity_id] else None,
        )

    def name(self, member: MemberSnapshot) -> str:
        """Return a readable name for a member."""
        entity_id = self.codes["iso3"][member.iso3] if member.iso3 else member.entity
        return member.label or self.names[entity_id or ""]


def read_packs(data_root: Path = DATA_ROOT) -> Packs:
    """Read the codes and names of the bundled geographic packs."""
    codes: defaultdict[str, dict[str, str]] = defaultdict(dict)
    names: dict[str, str] = {}
    for module in PACK_MODULES:
        path = data_root.joinpath(*module.split("."), "entities.sqlite")
        uri = f"{path.resolve().as_uri()}?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            names.update(conn.execute("SELECT entity_id, canonical_name FROM entities"))
            for system, value, entity_id in conn.execute(
                "SELECT system, value, entity_id FROM codes"
            ):
                codes[system][value] = entity_id
    return Packs(
        codes=dict(codes),
        iso3={entity_id: value for value, entity_id in codes["iso3"].items()},
        names=names,
    )
