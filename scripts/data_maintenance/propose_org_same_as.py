"""Propose Data Commons to OECD record links for packs/org/data/same_as.json.

Reads the bundled org datapacks and prints candidate pairs as JSON lines for
human review. A pair is proposed when a Data Commons org record (one carrying a
``dcid`` code) and an ``org/oecd:agency:*`` or ``org/oecd:provider:*`` record
share a normalized name, or when one record's alias equals the initials of the
other's name. Records already in same_as.json, on either side, are skipped. The
reviewer keeps the record that every common query for the institution reaches.
The script never writes the data file.

Usage:
    python -m scripts.data_maintenance.propose_org_same_as [DATA_ROOT]
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent.parent
DATA_ROOT = _REPO / "src/resolvekit/_data/org"
_SAME_AS = _REPO / "src/resolvekit/packs/org/data/same_as.json"
OECD_PREFIXES = ("org/oecd:agency:", "org/oecd:provider:")
_MIN_ACRONYM = 3
_STOPWORDS = frozenset({"and", "for", "of", "the", "de", "la", "le", "et", "des"})


def normalize(text: str) -> str:
    """Casefold, turn underscores and punctuation into spaces, squeeze spaces."""
    return " ".join(re.sub(r"[\W_]+", " ", text.casefold()).split())


def initials(text: str) -> str:
    """Initials of the content words in *text*: "Bank for Reconstruction" -> "br"."""
    words = normalize(text).split()
    return "".join(w[0] for w in words if w not in _STOPWORDS)


def load_names(data_root: Path) -> dict[str, tuple[bool, set[str]]]:
    """Map entity id to (has_dcid, every name) across all org module databases."""
    names: dict[str, set[str]] = defaultdict(set)
    dcid: set[str] = set()
    for db in sorted(data_root.glob("*/entities.sqlite")):
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
            for entity_id, name in conn.execute(
                "SELECT entity_id, canonical_name FROM entities"
                " UNION SELECT entity_id, value FROM names"
            ):
                names[entity_id].add(name)
            dcid.update(
                row[0]
                for row in conn.execute(
                    "SELECT entity_id FROM codes WHERE system = 'dcid'"
                )
            )
    return {eid: (eid in dcid, ns) for eid, ns in names.items()}


def match_reasons(left: Iterable[str], right: Iterable[str]) -> list[str]:
    """Name evidence linking two records, empty when there is none."""
    left, right = list(left), list(right)
    reasons = []
    shared = {normalize(n) for n in left} & {normalize(n) for n in right}
    reasons += [f"name: {n}" for n in sorted(shared) if n]
    for a, b in ((left, right), (right, left)):
        aliases = {normalize(n).replace(" ", "") for n in a}
        for name in b:
            acronym = initials(name)
            if len(acronym) >= _MIN_ACRONYM and acronym in aliases:
                reasons.append(f"acronym: {acronym} <- {name}")
    return reasons


def propose(data_root: Path, existing: dict[str, str]) -> list[dict[str, object]]:
    records = load_names(data_root)
    linked = set(existing) | set(existing.values())
    oecd = {
        eid: ns
        for eid, (_, ns) in records.items()
        if eid.startswith(OECD_PREFIXES) and eid not in linked
    }
    proposals: list[dict[str, object]] = []
    for eid, (has_dcid, ns) in sorted(records.items()):
        if not has_dcid or eid.startswith("org/oecd:") or eid in linked:
            continue
        for oecd_id, oecd_names in sorted(oecd.items()):
            if reasons := match_reasons(ns, oecd_names):
                proposals.append(
                    {
                        "dc_id": eid,
                        "oecd_id": oecd_id,
                        "dc_names": sorted(ns),
                        "oecd_names": sorted(oecd_names),
                        "evidence": reasons,
                    }
                )
    return proposals


def main(argv: list[str]) -> int:
    data_root = Path(argv[0]) if argv else DATA_ROOT
    existing = json.loads(_SAME_AS.read_text())
    proposals = propose(data_root, existing)
    for row in proposals:
        sys.stdout.write(json.dumps(row, ensure_ascii=False) + "\n")
    sys.stderr.write(f"{len(proposals)} proposed pairs for review\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
