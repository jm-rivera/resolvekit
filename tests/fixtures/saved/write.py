"""Write one saved file of each format, which test_saved_formats.py opens.

After a released version has written a format, keep its file and add a new one
beside it. Run with ``uv run python -m tests.fixtures.saved.write``.
"""

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from resolvekit import Resolver, ResolverSpec, SentinelBlocklist
from resolvekit._core.matching import Segment, build_segment, country_names
from resolvekit._core.model import CodeRecord, EntityRecord, NameRecord, RelationRecord
from resolvekit.capabilities import (
    Capability,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FuzzyMatching,
    Match,
    PreferTypes,
)
from resolvekit.evals import Dataset
from resolvekit.specs import Modules, Overlay, RecordSource

HERE = Path(__file__).parent
INPUTS = {
    "companies": [
        {"key": "17", "name": "Copper Finch", "reg": "007"},
        {"key": "18", "name": "Tern Tools", "reg": "008"},
    ],
    "aliases": [{"reg": "007", "alias": "Sunbird"}],
}
LABELS = {
    "version": 1,
    "pack_id": "custom",
    "cases": [
        {"id": "alias", "input": "Sunbird", "expected": "custom/17", "to": "reg"},
        {
            "id": "context",
            "input": "Tern Tools",
            "expected": {
                "kind": "resolved",
                "pack_id": "custom",
                "entity_id": "custom/18",
            },
            "min_tier": "exact",
            "tags": {"source": "invoice"},
        },
        {"id": "blocked", "input": "mystery", "expected": {"kind": "blocked"}},
        {"id": "absent", "input": "weather balloon", "expected": {"kind": "no_match"}},
        {
            "id": "parse",
            "operation": "parse",
            "input": "Sunbird left",
            "expected": [
                {
                    "start": 0,
                    "end": 7,
                    "identity": {"pack_id": "custom", "entity_id": "custom/17"},
                }
            ],
        },
        {
            "id": "suggest",
            "operation": "suggest",
            "input": "Copper F",
            "expected": [{"pack_id": "custom", "entity_id": "custom/17"}],
            "k": 1,
        },
    ],
}


@dataclass(frozen=True)
class Prefixed(Capability):
    """Read the ISO code after a prefix, such as ``code KEN``."""

    prefix: str

    name = "saved.prefixed"
    version = "1"
    batch_size = 8
    hint_keys = frozenset({"year", "sector"})
    overrides_stored = True

    def match(self, question):
        found, _, code = question.text.partition(self.prefix)
        return Match(code=("iso3", code)) if code and not found else None


# ID, type, names, codes, and the area around the record.
PLACES = [
    (
        "country/KEN",
        "geo.country",
        ["Kenya", "Ke\u0144ska"],
        [("iso2", "KE"), ("iso3", "KEN")],
        None,
    ),
    (
        "nairobi",
        "geo.admin1",
        ["Nairobi County"],
        [("iso3166_2", "KE-30")],
        "country/KEN",
    ),
    ("karen", "geo.city", ["Karen", "\u041a\u0430\u0440\u0435\u043d"], [], "nairobi"),
    ("ruiru", "geo.city", ["Saint Mary's (SM)", "Ward 12 North"], [], "country/KEN"),
    (
        "agency",
        "org.government_organization",
        ["Kenya Ministry of Roads"],
        [],
        "country/KEN",
    ),
    ("company", "org.company", ["Copper Finch Mining Ltd"], [], "country/KEN"),
]


def index_of_places() -> Segment:
    """Build the index of the names of ``PLACES``."""
    records = {
        key: EntityRecord(
            entity_id=key,
            entity_type=kind,
            canonical_name=names[0],
            canonical_name_norm=names[0].casefold(),
            names=[
                NameRecord(value=name, value_norm=name, kind="alias") for name in names
            ],
            codes=[
                CodeRecord(system=system, value=code, value_norm=code)
                for system, code in codes
            ],
            relations=[RelationRecord(relation_type="contained_in", target_id=area)]
            if area
            else [],
            attributes={"centroid_lat": -1.3, "centroid_lon": 36.7},
            prominence=0.25,
        )
        for key, kind, names, codes, area in PLACES
    }
    return build_segment(
        records,
        read=lambda ids: {},
        country_names=lambda: country_names(records.values()),
    )


def write_recipe_with_dates() -> None:
    recipe = ResolverSpec(
        sources=[
            RecordSource(
                "companies",
                name="name",
                id="key",
                valid_from="start",
                valid_until="end",
                cache=False,
            )
        ],
        overlays=[
            Overlay(
                "additions",
                link_on=["name"],
                columns={"id": "key"},
                on_miss="mint",
                valid_from="start",
                valid_until="end",
                cache=False,
            )
        ],
        warm=False,
    )
    (HERE / "recipe_with_dates.json").write_text(
        recipe.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )


def main() -> None:
    write_recipe_with_dates()
    index_of_places().save(HERE / "places.names", source="places")
    own = ResolverSpec(
        sources=[Modules(["geo.countries"])],
        capabilities=[DefaultMatching(), ForDomain("geo", [Prefixed("code ")])],
        warm=False,
    )
    (HERE / "recipe_with_own_capability.json").write_text(
        own.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    recipe = ResolverSpec(
        sources=[
            RecordSource("companies", name="name", id="key", codes=["reg"], cache=False)
        ],
        overlays=[
            Overlay("aliases", link_on=["reg"], add_aliases="alias", cache=False)
        ],
        capabilities=[
            DefaultMatching(),
            ForDomain("custom", [FuzzyMatching(), ExactMatching()]),
            PreferTypes(["fund", "company"]),
        ],
        sentinel_blocklist=SentinelBlocklist(extra={"mystery"}),
        warm=False,
    )
    (HERE / "recipe.json").write_text(
        recipe.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    labels = json.dumps(LABELS, indent=2) + "\n"
    (HERE / "dataset.json").write_text(labels, encoding="utf-8")
    shutil.rmtree(HERE / "bundle", ignore_errors=True)
    with (
        Resolver.from_spec(recipe, inputs=INPUTS) as resolver,
        resolver.snapshot() as snapshot,
    ):
        snapshot.export(HERE / "bundle")
        report = Dataset.from_json(labels).evaluate(resolver)
    report.assert_passed()
    (HERE / "report.json").write_text(
        report.to_json(full=True) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
