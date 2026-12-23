"""Accuracy gate for text in capitals.

Resolves two lists without context, once with every geo pack and once with the
organization packs as well, and compares the counts with
``benchmarks/capitals_eval_gate.json``:

- Place names: the names and aliases in ``geo_cities`` and ``geo_admin``, in
  capitals. The rows with a synthetic typo are left out. An answer is right when
  it is the entity the name was taken from, so a namesake counts as wrong.
- Acronyms: the organization names in
  ``benchmarks/data/organization_acronyms.csv``. None of them should resolve to a
  place.

The gate fails when right answers fall, or when wrong answers or acronyms matched
to a place rise. It needs the optional geo packs, and a missing pack, list or
gate file ends the run with an error. ``benchmarks/README.md`` says how to change
the limits.

Run: uv run python -m scripts.benchmark.check_capitals_eval_gate
"""

from __future__ import annotations

import csv
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from benchmarks.core.loader import load_dataset
from resolvekit import Resolver
from resolvekit.types import ResolutionResult, ResolutionStatus

_REPO_ROOT = Path(__file__).parent.parent.parent

_GEO_MODULES = [
    "geo.continents",
    "geo.regions",
    "geo.continental_unions",
    "geo.countries",
    "geo.admin1",
    "geo.admin2",
    "geo.admin3",
    "geo.admin4",
    "geo.admin5",
    "geo.cities",
]
# The organization modules that ``Resolver.auto()`` loads.
_ORG_MODULES = [
    "org.governments",
    "org.companies",
    "org.providers",
    "org.political_parties",
    "org.lenders",
    "org.data_sources",
]
MODULE_SETS = {"geo": _GEO_MODULES, "geo_and_org": _GEO_MODULES + _ORG_MODULES}

# Regions and groups are left out: some of their names are acronyms of
# organizations, such as NATO.
_PLACE_TYPES = frozenset(
    {
        "geo.continent",
        "geo.country",
        "geo.admin1",
        "geo.admin2",
        "geo.admin3",
        "geo.admin4",
        "geo.admin5",
        "geo.city",
    }
)


@dataclass(frozen=True, kw_only=True)
class GateConfig:
    """Paths for the capitals gate check.

    Args:
        gate_json: Path to the committed limits.
        acronyms_csv: Path to the ``query,wikidata_id`` list of acronyms.
    """

    gate_json: Path = _REPO_ROOT / "benchmarks" / "capitals_eval_gate.json"
    acronyms_csv: Path = (
        _REPO_ROOT / "benchmarks" / "data" / "organization_acronyms.csv"
    )


@dataclass(frozen=True, kw_only=True)
class Counts:
    """Answers of one resolver to both lists."""

    place_names: int
    right: int
    ambiguous: int
    wrong: int
    acronyms: int
    acronyms_matched: int


def _load_place_names() -> list[tuple[str, tuple[str, ...]]]:
    """Return each name in capitals with the IDs that are right for it."""
    return [
        (row.text.upper(), row.expected_ids)
        for dataset in ("geo_cities", "geo_admin")
        for row in load_dataset(dataset)
        if row.source != "synthetic"
    ]


def _load_acronyms(path: Path) -> list[str]:
    with path.open(encoding="utf-8", newline="") as fh:
        return [row["query"] for row in csv.DictReader(fh)]


def _resolve(resolver: Resolver, text: str) -> ResolutionResult:
    """Resolve ``text``, and raise if a pack failed instead of answering."""
    result = resolver.resolve(text, as_result=True)
    if result.status is ResolutionStatus.ERROR or result._pack_failures:
        raise RuntimeError(f"resolving {text!r} failed: {result!r}")
    return result


def _is_place(resolver: Resolver, entity_id: str) -> bool:
    entity = resolver.entity(entity_id)
    if entity is None:
        raise RuntimeError(f"no entity for the answer {entity_id!r}")
    return entity.entity_type in _PLACE_TYPES


def measure(
    *,
    resolver: Resolver,
    place_names: Sequence[tuple[str, tuple[str, ...]]],
    acronyms: Sequence[str],
) -> Counts:
    """Resolve both lists and count the answers.

    Args:
        resolver: Resolver to measure.
        place_names: Names with the entity IDs that are right for them.
        acronyms: Names that should not resolve to a place.

    Returns:
        The counts that the gate compares with its limits.
    """
    right = ambiguous = wrong = matched = 0
    for text, expected_ids in place_names:
        result = _resolve(resolver, text)
        if result.status is ResolutionStatus.AMBIGUOUS:
            ambiguous += 1
        elif result.entity_id in expected_ids:
            right += 1
        elif result.entity_id is not None:
            wrong += 1
    for text in acronyms:
        entity_id = _resolve(resolver, text).entity_id
        if entity_id is not None and _is_place(resolver, entity_id):
            matched += 1
    return Counts(
        place_names=len(place_names),
        right=right,
        ambiguous=ambiguous,
        wrong=wrong,
        acronyms=len(acronyms),
        acronyms_matched=matched,
    )


def check_counts(*, counts: Counts, limits: dict[str, int]) -> list[str]:
    """Return one line for each limit that ``counts`` breaks.

    Args:
        counts: Measured counts for one set of packs.
        limits: The entry for the same packs in the gate file.

    Returns:
        The problems found, empty when the check passes.
    """
    problems = []
    if counts.place_names != limits["place_names"]:
        problems.append(
            f"{counts.place_names} place names, expected {limits['place_names']}"
        )
    if counts.acronyms != limits["acronyms"]:
        problems.append(f"{counts.acronyms} acronyms, expected {limits['acronyms']}")
    if counts.right < limits["min_right"]:
        problems.append(f"right answers {counts.right} < {limits['min_right']}")
    if counts.wrong > limits["max_wrong"]:
        problems.append(f"wrong answers {counts.wrong} > {limits['max_wrong']}")
    if counts.acronyms_matched > limits["max_acronyms_matched"]:
        problems.append(
            f"acronyms matched to a place {counts.acronyms_matched} "
            f"> {limits['max_acronyms_matched']}"
        )
    return problems


def check_gate(*, config: GateConfig) -> int:
    """Measure both sets of packs and compare them with the committed limits.

    Args:
        config: Paths to the gate file and the list of acronyms.

    Returns:
        0 on pass, 1 when a limit is broken.
    """
    gate = json.loads(config.gate_json.read_text(encoding="utf-8"))
    place_names = _load_place_names()
    acronyms = _load_acronyms(config.acronyms_csv)

    exit_code = 0
    for name, module_ids in MODULE_SETS.items():
        limits = gate[name]
        with Resolver.from_modules(module_ids=module_ids) as resolver:
            counts = measure(
                resolver=resolver, place_names=place_names, acronyms=acronyms
            )
        print(
            f"capitals eval gate, {name}: {counts.place_names} place names: "
            f"{counts.right} right, {counts.ambiguous} ambiguous, "
            f"{counts.wrong} wrong; {counts.acronyms} acronyms: "
            f"{counts.acronyms_matched} matched to a place"
        )
        problems = check_counts(counts=counts, limits=limits)
        if problems:
            exit_code = 1
            print(
                f"capitals eval gate FAILED, {name}: " + "; ".join(problems),
                file=sys.stderr,
            )
    if exit_code == 0:
        print("capitals eval gate passed")
    return exit_code


if __name__ == "__main__":
    sys.exit(check_gate(config=GateConfig()))
