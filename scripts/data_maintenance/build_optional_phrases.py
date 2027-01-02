"""Build the phrases that may stand before a country's name, such as "republic of".

Reads the bundled ``geo.countries`` names. A phrase is a candidate when a country
has both "<phrase> <name>" and "<name>" as names, as Slovenia has "Republic of
Slovenia" and "Slovenia". ``snapshots/optional_phrases_review.json`` decides
which candidates are shipped. Every candidate held by ``min_countries``
countries needs a decision there.

A phrase never leads to a country in ``exceptions``. The script adds a country
when the catalogue gives "<phrase> <its name>" to another one, as "Republic of
China" is a name of Taiwan. The review file adds those the catalogue cannot show, and
under ``kept`` it names those for which the phrase still means the country itself.
The shipped file lists every name of these countries without accents, so that
they also apply to a user's own list, whatever its IDs.

Run ``uv run python -m scripts.data_maintenance.build_optional_phrases`` after a
change to the names in ``geo.countries``.
"""

from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from resolvekit._core.store import EntityStore
from resolvekit._core.util.normalization import fold_for_match

_REPO_ROOT = Path(__file__).parents[2]
_COUNTRY = "geo.country"
_STRAIGHT, _CURLY = "'", "\N{RIGHT SINGLE QUOTATION MARK}"
_PHRASE_END = re.compile(rf"\s|{_STRAIGHT}|{_CURLY}")


@dataclass(frozen=True, kw_only=True)
class BuildConfig:
    """Inputs and output of one build.

    Args:
        min_countries: Countries that must hold a phrase before it needs a review.
    """

    min_countries: int = 3
    review: Path = Path(__file__).parent / "snapshots" / "optional_phrases_review.json"
    output: Path = (
        _REPO_ROOT / "src/resolvekit/_core/matching/data/optional_phrases.json"
    )


def country_names(store: EntityStore) -> dict[str, set[str]]:
    """Return the names of each country in *store*, as the geo pack normalizes them."""
    return {
        entity.entity_id: {
            entity.canonical_name_norm,
            *(name.value_norm for name in entity.names),
        }
        for entity in store.list_entities_by_type(entity_type=_COUNTRY)
    }


def candidate_phrases(names: dict[str, set[str]]) -> dict[str, set[str]]:
    """Return each phrase that a country's own names show to be optional.

    The phrase keeps its apostrophe and drops its final space. The value is the
    set of countries that show it.
    """
    holders: defaultdict[str, set[str]] = defaultdict(set)
    for entity_id, own in names.items():
        for name in own:
            for end in _PHRASE_END.finditer(name):
                if name[end.end() :] in own:
                    holders[name[: end.end()].rstrip()].add(entity_id)
    return holders


def conflicting_countries(
    names: dict[str, set[str]], phrases: list[str]
) -> dict[str, str]:
    """Return countries whose name behind a phrase names another country.

    The value is one such name. Accents are ignored, and the names of all
    languages are compared, so "republic of china" also covers "republik china".
    """
    owners: defaultdict[str, set[str]] = defaultdict(set)
    for entity_id, own in names.items():
        for name in own:
            owners[fold_for_match(name)].add(entity_id)
    found = {}
    for entity_id in sorted(names):
        for name in sorted(fold_for_match(n) for n in names[entity_id]):
            for phrase in phrases:
                gap = "" if phrase.endswith((_STRAIGHT, _CURLY)) else " "
                full = f"{fold_for_match(phrase)}{gap}{name}"
                if owners.get(full, {entity_id}) != {entity_id} and owners[name] == {
                    entity_id
                }:
                    found.setdefault(entity_id, full)
    return found


def build(*, store: EntityStore, config: BuildConfig) -> dict[str, object]:
    """Return the content of the shipped file.

    Raises:
        ValueError: If a candidate has no decision, an accepted phrase is no longer
            a candidate, or a kept country is no longer in conflict.
    """
    review = json.loads(config.review.read_text("utf-8"))
    names = country_names(store)
    holders = candidate_phrases(names)
    accepted = set(review["accepted"])
    undecided = {
        phrase
        for phrase, held_by in holders.items()
        if len(held_by) >= config.min_countries
    } - (accepted | set(review["rejected"]))
    if undecided:
        raise ValueError(f"Review these phrases: {sorted(undecided)}")
    if stale := accepted - set(holders):
        raise ValueError(f"No longer a candidate, remove: {sorted(stale)}")

    # Texts use the straight and the curly apostrophe alike.
    phrases = sorted(
        accepted | {phrase.replace(_CURLY, _STRAIGHT) for phrase in accepted}
    )
    conflicting = conflicting_countries(names, phrases)
    if stale := set(review["kept"]) - set(conflicting):
        raise ValueError(f"No longer in conflict, remove: {sorted(stale)}")
    conflicts = {
        entity_id: f'"{name}" is a name of another country.'
        for entity_id, name in conflicting.items()
        if entity_id not in review["kept"]
    }
    reasons = {**conflicts, **review["exceptions"]}
    return {
        "version": "1.0",
        "note": (
            "Phrases that may stand before a country's name without being stored "
            "with it, and countries they must not lead to. Generated from "
            "geo.countries by scripts/data_maintenance/build_optional_phrases.py; "
            "do not edit by hand."
        ),
        "phrases": phrases,
        "exceptions": [
            {
                "id": entity_id,
                "reason": reason,
                "names": sorted({fold_for_match(name) for name in names[entity_id]}),
            }
            for entity_id, reason in sorted(reasons.items())
        ],
    }


def main(*, config: BuildConfig) -> int:
    """Write the phrase list."""
    from resolvekit import Resolver

    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        payload = build(store=resolver._runner.store_for_domain("geo"), config=config)
    config.output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"written to {config.output}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        raise SystemExit(
            "build_optional_phrases.py takes no CLI arguments. Configure it by "
            "editing BuildConfig(...) in this block."
        )
    sys.exit(main(config=BuildConfig()))
