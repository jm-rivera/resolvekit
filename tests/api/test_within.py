"""Tests for Resolver.within().

Unit tests use MockEntityStore + PipelineRunner (no bundled data).
Integration tests marked @pytest.mark.integration require the bundled geo pack
with containment data.  They are skipped automatically if missing.
"""

from __future__ import annotations

import shutil
import sqlite3
from collections import Counter
from collections.abc import Collection
from contextlib import closing
from datetime import date
from pathlib import Path
from random import Random
from typing import cast

import pytest

from resolvekit.core.api import Resolver
from resolvekit.core.engine import PipelineRunner
from resolvekit.core.engine.decision import ThresholdDecisionPolicy
from resolvekit.core.errors import (
    AmbiguousGroupError,
    AmbiguousResolutionError,
    EntityNotFoundError,
    GroupCoverageError,
    UnknownCodeSystemError,
)
from resolvekit.core.explain import NullTraceSink
from resolvekit.core.model import (
    Candidate,
    EntityRecord,
    RelationRecord,
    ResolutionContext,
)
from resolvekit.core.model.entity import CodeRecord
from resolvekit.core.store import EntityStore
from resolvekit.packs.geo.constraints import GeoContainmentConstraint
from tests.conftest import MockEntityStore, make_query

_DEFAULT_POLICY = ThresholdDecisionPolicy(
    confidence_threshold=0.8, min_gap=0.1, gap_inclusive=True
)

# ---------------------------------------------------------------------------
# Module-level guard: check whether the bundled geo pack has containment data
# ---------------------------------------------------------------------------


def _geo_pack_has_containment() -> bool:
    """Return True iff the bundled geo pack contains geographic containment data."""
    try:
        from resolvekit import Resolver as PublicResolver

        r = PublicResolver.from_modules(
            module_ids=["geo.countries", "geo.regions", "geo.continents"]
        )
        try:
            results = r.within("Africa", entity_type="geo.country")
            return len(results) > 0
        finally:
            r.close()
    except Exception:
        return False


_GEO_PACK_HAS_CONTAINMENT = _geo_pack_has_containment()

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_resolver(
    entities: dict[str, EntityRecord],
    *,
    names: dict[str, list[str]] | None = None,
    pack_id: str = "geo",
) -> Resolver:
    """Build a test resolver backed by a MockEntityStore.

    *pack_id* must be non-None for lookup_name_exact to work (StoreView skips
    stores whose pack_id is None).
    """
    store = MockEntityStore(entities=entities, names=names or {})
    return _resolver_for_store(store, pack_id=pack_id)


def _resolver_for_store(store: MockEntityStore, *, pack_id: str = "geo") -> Resolver:
    runner = PipelineRunner(
        trace_sink=NullTraceSink(),
        store=store,
        sources=[],
        decision_policy=_DEFAULT_POLICY,
        pack_id=pack_id,
    )
    return Resolver(runner=runner)


def _country(
    entity_id: str,
    name: str,
    relations: list[RelationRecord] | None = None,
    codes: list[CodeRecord] | None = None,
) -> EntityRecord:
    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.country",
        canonical_name=name,
        canonical_name_norm=name.lower(),
        relations=relations or [],
        codes=codes or [],
    )


def _region(
    entity_id: str,
    name: str,
    relations: list[RelationRecord] | None = None,
) -> EntityRecord:
    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.region",
        canonical_name=name,
        canonical_name_norm=name.lower(),
        relations=relations or [],
    )


def _subregion(
    entity_id: str,
    name: str,
    relations: list[RelationRecord] | None = None,
) -> EntityRecord:
    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.subregion",
        canonical_name=name,
        canonical_name_norm=name.lower(),
        relations=relations or [],
    )


def _ids(records: object) -> list[str]:
    return [e.entity_id for e in cast(list[EntityRecord], records)]


# ---------------------------------------------------------------------------
# Unit: within() — one-hop (direct children)
# ---------------------------------------------------------------------------


class TestWithinOneHop:
    def test_one_hop_returns_direct_child(self) -> None:
        africa = _region("wikidataId/Q15", "Africa")
        east_africa = _region(
            "m49/014",
            "Eastern Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        resolver = _make_resolver(
            {"wikidataId/Q15": africa, "m49/014": east_africa},
            names={"africa": ["wikidataId/Q15"]},
        )

        result = cast(list[EntityRecord], resolver.within("Africa"))

        assert len(result) == 1
        assert result[0].entity_id == "m49/014"

    def test_one_hop_returns_multiple_direct_children(self) -> None:
        africa = _region("wikidataId/Q15", "Africa")
        north = _region(
            "m49/015",
            "Northern Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        sub = _region(
            "m49/202",
            "Sub-Saharan Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        resolver = _make_resolver(
            {"wikidataId/Q15": africa, "m49/015": north, "m49/202": sub},
            names={"africa": ["wikidataId/Q15"]},
        )

        result = cast(list[EntityRecord], resolver.within("Africa"))

        ids = {e.entity_id for e in result}
        assert ids == {"m49/015", "m49/202"}


# ---------------------------------------------------------------------------
# Unit: within() — recursive multi-hop
# ---------------------------------------------------------------------------


class TestWithinRecursive:
    def _make_africa_tree(self) -> tuple[Resolver, dict[str, EntityRecord]]:
        """Build a 3-level Africa → Sub-Saharan → Eastern Africa → country tree."""
        africa = _region("wikidataId/Q15", "Africa")
        sub_saharan = _region(
            "m49/202",
            "Sub-Saharan Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        east_africa = _region(
            "m49/014",
            "Eastern Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="m49/202")
            ],
        )
        kenya = _country(
            "country/KEN",
            "Kenya",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="m49/014")
            ],
            codes=[CodeRecord(system="iso3", value="KEN", value_norm="ken")],
        )
        entities = {
            "wikidataId/Q15": africa,
            "m49/202": sub_saharan,
            "m49/014": east_africa,
            "country/KEN": kenya,
        }
        resolver = _make_resolver(entities, names={"africa": ["wikidataId/Q15"]})
        return resolver, entities

    def test_recursive_multi_hop_reaches_country(self) -> None:
        resolver, _ = self._make_africa_tree()

        result = cast(list[EntityRecord], resolver.within("Africa"))

        ids = {e.entity_id for e in result}
        assert "country/KEN" in ids
        assert "m49/202" in ids
        assert "m49/014" in ids
        # container itself must NOT be in results
        assert "wikidataId/Q15" not in ids

    def test_recursive_is_default(self) -> None:
        resolver, _ = self._make_africa_tree()

        result_default = cast(list[EntityRecord], resolver.within("Africa"))
        result_explicit = cast(
            list[EntityRecord], resolver.within("Africa", recursive=True)
        )

        assert {e.entity_id for e in result_default} == {
            e.entity_id for e in result_explicit
        }


# ---------------------------------------------------------------------------
# Unit: within() — entity_type filter
# ---------------------------------------------------------------------------


class TestWithinEntityTypeFilter:
    def test_entity_type_filter_excludes_intermediate_regions(self) -> None:
        """Intermediate regions are traversed but excluded from output when filtered."""
        africa = _region("wikidataId/Q15", "Africa")
        sub_saharan = _region(
            "m49/202",
            "Sub-Saharan Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        east_africa = _region(
            "m49/014",
            "Eastern Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="m49/202")
            ],
        )
        kenya = _country(
            "country/KEN",
            "Kenya",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="m49/014")
            ],
        )
        resolver = _make_resolver(
            {
                "wikidataId/Q15": africa,
                "m49/202": sub_saharan,
                "m49/014": east_africa,
                "country/KEN": kenya,
            },
            names={"africa": ["wikidataId/Q15"]},
        )

        result = cast(
            list[EntityRecord],
            resolver.within("Africa", entity_type="geo.country"),
        )

        ids = {e.entity_id for e in result}
        # Only the country, not the intermediate regions
        assert ids == {"country/KEN"}

    def test_entity_type_list_input(self) -> None:
        africa = _region("wikidataId/Q15", "Africa")
        sub_saharan = _subregion(
            "m49/202",
            "Sub-Saharan Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        kenya = _country(
            "country/KEN",
            "Kenya",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="m49/202")
            ],
        )
        resolver = _make_resolver(
            {
                "wikidataId/Q15": africa,
                "m49/202": sub_saharan,
                "country/KEN": kenya,
            },
            names={"africa": ["wikidataId/Q15"]},
        )

        result = cast(
            list[EntityRecord],
            resolver.within("Africa", entity_type=["geo.country", "geo.subregion"]),
        )

        ids = {e.entity_id for e in result}
        # Both types returned
        assert "m49/202" in ids
        assert "country/KEN" in ids

    def test_entity_type_filter_selects_subregion(self) -> None:
        """within(entity_type="geo.subregion") returns M.49 sub-regions, not geo.region siblings."""
        africa = _region("wikidataId/Q15", "Africa")
        # Geographic M.49 sub-region (canonical)
        east_africa = _subregion(
            "m49/014",
            "Eastern Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        # Statistical aggregate (geo.region) sibling
        stat_group = _region(
            "undata-geo/G00014000",
            "Eastern Africa Statistical",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        resolver = _make_resolver(
            {
                "wikidataId/Q15": africa,
                "m49/014": east_africa,
                "undata-geo/G00014000": stat_group,
            },
            names={"africa": ["wikidataId/Q15"]},
        )

        result = cast(
            list[EntityRecord],
            resolver.within("Africa", entity_type="geo.subregion"),
        )

        ids = {e.entity_id for e in result}
        # Only the geo.subregion node is returned
        assert "m49/014" in ids
        # The geo.region statistical sibling is excluded
        assert "undata-geo/G00014000" not in ids


# ---------------------------------------------------------------------------
# Unit: within() — recursive=False (direct children only)
# ---------------------------------------------------------------------------


class TestWithinNonRecursive:
    def test_recursive_false_returns_only_direct_children(self) -> None:
        africa = _region("wikidataId/Q15", "Africa")
        sub_saharan = _region(
            "m49/202",
            "Sub-Saharan Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        kenya = _country(
            "country/KEN",
            "Kenya",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="m49/202")
            ],
        )
        resolver = _make_resolver(
            {
                "wikidataId/Q15": africa,
                "m49/202": sub_saharan,
                "country/KEN": kenya,
            },
            names={"africa": ["wikidataId/Q15"]},
        )

        result = cast(list[EntityRecord], resolver.within("Africa", recursive=False))

        ids = {e.entity_id for e in result}
        # Only direct child — not the grandchild country
        assert ids == {"m49/202"}


# ---------------------------------------------------------------------------
# Unit: within() — max_depth bound
# ---------------------------------------------------------------------------


class TestWithinMaxDepth:
    def test_max_depth_one_matches_non_recursive(self) -> None:
        africa = _region("wikidataId/Q15", "Africa")
        sub_saharan = _region(
            "m49/202",
            "Sub-Saharan Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        east_africa = _region(
            "m49/014",
            "Eastern Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="m49/202")
            ],
        )
        resolver = _make_resolver(
            {
                "wikidataId/Q15": africa,
                "m49/202": sub_saharan,
                "m49/014": east_africa,
            },
            names={"africa": ["wikidataId/Q15"]},
        )

        result_depth1 = cast(list[EntityRecord], resolver.within("Africa", max_depth=1))
        result_no_recurse = cast(
            list[EntityRecord], resolver.within("Africa", recursive=False)
        )

        assert {e.entity_id for e in result_depth1} == {
            e.entity_id for e in result_no_recurse
        }

    def test_max_depth_two_stops_at_second_hop(self) -> None:
        africa = _region("wikidataId/Q15", "Africa")
        sub_saharan = _region(
            "m49/202",
            "Sub-Saharan Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        east_africa = _region(
            "m49/014",
            "Eastern Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="m49/202")
            ],
        )
        kenya = _country(
            "country/KEN",
            "Kenya",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="m49/014")
            ],
        )
        resolver = _make_resolver(
            {
                "wikidataId/Q15": africa,
                "m49/202": sub_saharan,
                "m49/014": east_africa,
                "country/KEN": kenya,
            },
            names={"africa": ["wikidataId/Q15"]},
        )

        result = cast(list[EntityRecord], resolver.within("Africa", max_depth=2))

        ids = {e.entity_id for e in result}
        assert "m49/202" in ids
        assert "m49/014" in ids
        # Country is at depth 3 — excluded by max_depth=2
        assert "country/KEN" not in ids


# ---------------------------------------------------------------------------
# Unit: within() — DAG dedup (diamond paths)
# ---------------------------------------------------------------------------


class TestWithinDagDedup:
    def test_child_reachable_via_two_paths_returned_once(self) -> None:
        """Americas → LAC → South America → country, AND Americas → continent → country.

        Kenya is reachable via two paths: Americas → region_a → KEN and
        Americas → region_b → KEN.  Must appear once in results.
        """
        americas = _region("wikidataId/Q828", "Americas")
        region_a = _region(
            "m49/region_a",
            "Region A",
            relations=[
                RelationRecord(
                    relation_type="contained_in", target_id="wikidataId/Q828"
                )
            ],
        )
        region_b = _region(
            "m49/region_b",
            "Region B",
            relations=[
                RelationRecord(
                    relation_type="contained_in", target_id="wikidataId/Q828"
                )
            ],
        )
        # Country reachable from both region_a and region_b
        country_x = _country(
            "country/XXX",
            "Country X",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="m49/region_a"),
                RelationRecord(relation_type="contained_in", target_id="m49/region_b"),
            ],
        )
        resolver = _make_resolver(
            {
                "wikidataId/Q828": americas,
                "m49/region_a": region_a,
                "m49/region_b": region_b,
                "country/XXX": country_x,
            },
            names={"americas": ["wikidataId/Q828"]},
        )

        result = cast(list[EntityRecord], resolver.within("Americas"))

        ids = [e.entity_id for e in result]
        assert ids.count("country/XXX") == 1


# ---------------------------------------------------------------------------
# Unit: within() — to= pivot
# ---------------------------------------------------------------------------


class TestWithinToPivot:
    def test_to_iso3_with_entity_type_filter(self) -> None:
        africa = _region("wikidataId/Q15", "Africa")
        east_africa = _region(
            "m49/014",
            "Eastern Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        kenya = _country(
            "country/KEN",
            "Kenya",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="m49/014")
            ],
            codes=[CodeRecord(system="iso3", value="KEN", value_norm="ken")],
        )
        resolver = _make_resolver(
            {
                "wikidataId/Q15": africa,
                "m49/014": east_africa,
                "country/KEN": kenya,
            },
            names={"africa": ["wikidataId/Q15"]},
        )

        result = resolver.within("Africa", entity_type="geo.country", to="iso3")

        assert result == ["KEN"]

    def test_to_returns_none_for_missing_code(self) -> None:
        africa = _region("wikidataId/Q15", "Africa")
        # Country has no iso3 code
        country_no_code = _country(
            "country/ZZZ",
            "Nowhere",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        resolver = _make_resolver(
            {"wikidataId/Q15": africa, "country/ZZZ": country_no_code},
            names={"africa": ["wikidataId/Q15"]},
        )

        result = resolver.within("Africa", to="iso3")

        assert result == [None]

    def test_code_system_falls_back_to_the_record(self) -> None:
        """An entity without the code gives what its record gives: here, an attribute."""

        class Store(MockEntityStore):
            def code_systems(self) -> frozenset[str]:
                return frozenset({"sku"})

        coded = _country("country/AAA", "Coded", _contained_in("wikidataId/Q15"))
        coded.codes.append(CodeRecord(system="sku", value="S-1", value_norm="s-1"))
        described = _country("country/BBB", "Other", _contained_in("wikidataId/Q15"))
        described.attributes["sku"] = "S-2"
        entities = {e.entity_id: e for e in (coded, described)}
        entities["wikidataId/Q15"] = _region("wikidataId/Q15", "Africa")
        resolver = _resolver_for_store(Store(entities=entities))

        assert resolver.within("wikidataId/Q15", to="sku") == ["S-1", "S-2"]

        del described.attributes["sku"]
        with pytest.raises(UnknownCodeSystemError):
            resolver.within("wikidataId/Q15", to="sku")


# ---------------------------------------------------------------------------
# Unit: within() — error cases
# ---------------------------------------------------------------------------


class TestWithinErrorCases:
    def test_unknown_to_raises_unknown_code_system_error(self) -> None:
        africa = _region("wikidataId/Q15", "Africa")
        resolver = _make_resolver(
            {"wikidataId/Q15": africa},
            names={"africa": ["wikidataId/Q15"]},
        )

        with pytest.raises(UnknownCodeSystemError):
            resolver.within("Africa", to="no_such_system_xyz")

    def test_non_scalar_to_raises_unknown_code_system_error(self) -> None:
        africa = _region("wikidataId/Q15", "Africa")
        resolver = _make_resolver(
            {"wikidataId/Q15": africa},
            names={"africa": ["wikidataId/Q15"]},
        )

        with pytest.raises(UnknownCodeSystemError):
            resolver.within("Africa", to="aliases")

    def test_unknown_container_raises_entity_not_found_error(self) -> None:
        resolver = _make_resolver({})

        with pytest.raises(EntityNotFoundError):
            resolver.within("NoSuchRegionXYZ")

    def test_ambiguous_container_raises_ambiguous_resolution_error(self) -> None:
        entity_a = _region("region/A", "Ambiguous")
        entity_b = _region("region/B", "Ambiguous")
        resolver = _make_resolver(
            {"region/A": entity_a, "region/B": entity_b},
            names={"ambiguous": ["region/A", "region/B"]},
        )

        with pytest.raises(AmbiguousResolutionError):
            resolver.within("Ambiguous")

    def test_geo_hierarchy_preference_picks_m49_node(self) -> None:
        """When a name matches a geo.subregion m49/* node and a geo.region twin, within() picks the subregion."""
        # m49 canonical sub-region node (geo.subregion after promotion)
        m49_region = _subregion(
            "m49/155",
            "Western Europe",
            relations=[],
        )
        # Non-canonical statistical aggregate with the same name
        oecd_region = EntityRecord(
            entity_id="undata-geo/G00130000",
            entity_type="geo.region",
            canonical_name="Western Europe",
            canonical_name_norm="western europe",
            relations=[],
        )
        child = _country(
            "country/DEU",
            "Germany",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="m49/155")
            ],
        )
        resolver = _make_resolver(
            {
                "m49/155": m49_region,
                "undata-geo/G00130000": oecd_region,
                "country/DEU": child,
            },
            names={"western europe": ["m49/155", "undata-geo/G00130000"]},
        )

        # Should resolve to the m49 node without raising AmbiguousResolutionError
        result = cast(list[EntityRecord], resolver.within("Western Europe"))
        ids = {e.entity_id for e in result}
        # Germany is a child of the m49 node — it should be in results
        assert "country/DEU" in ids

    def test_geo_hierarchy_preference_picks_continent_type(self) -> None:
        """When a name matches a geo.continent entity and another entity, within() picks the continent."""
        continent = EntityRecord(
            entity_id="wikidataId/Q828",
            entity_type="geo.continent",
            canonical_name="Americas",
            canonical_name_norm="americas",
            relations=[],
        )
        stat_region = EntityRecord(
            entity_id="undata-geo/G00134000",
            entity_type="geo.region",
            canonical_name="Americas",
            canonical_name_norm="americas",
            relations=[],
        )
        child = _country(
            "country/CAN",
            "Canada",
            relations=[
                RelationRecord(
                    relation_type="contained_in", target_id="wikidataId/Q828"
                )
            ],
        )
        resolver = _make_resolver(
            {
                "wikidataId/Q828": continent,
                "undata-geo/G00134000": stat_region,
                "country/CAN": child,
            },
            names={"americas": ["wikidataId/Q828", "undata-geo/G00134000"]},
        )

        result = cast(list[EntityRecord], resolver.within("Americas"))
        ids = {e.entity_id for e in result}
        assert "country/CAN" in ids

    def test_ambiguous_among_non_geo_nodes_still_raises(self) -> None:
        """Two non-canonical same-name entities (no m49/*, no geo.continent) → still raises."""
        entity_a = EntityRecord(
            entity_id="undata-geo/A",
            entity_type="geo.region",
            canonical_name="Duplicate",
            canonical_name_norm="duplicate",
            relations=[],
        )
        entity_b = EntityRecord(
            entity_id="undata-geo/B",
            entity_type="geo.region",
            canonical_name="Duplicate",
            canonical_name_norm="duplicate",
            relations=[],
        )
        resolver = _make_resolver(
            {"undata-geo/A": entity_a, "undata-geo/B": entity_b},
            names={"duplicate": ["undata-geo/A", "undata-geo/B"]},
        )

        with pytest.raises(AmbiguousResolutionError):
            resolver.within("Duplicate")

    def test_entity_type_region_excludes_subregion(self) -> None:
        """entity_type="geo.region" does NOT return geo.subregion nodes."""
        africa = _region("wikidataId/Q15", "Africa")
        # geo.subregion node (the M.49 canonical node after promotion)
        sub_saharan_sub = _subregion(
            "m49/202",
            "Sub-Saharan Africa",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        # True geo.region statistical aggregate sibling
        stat_agg = _region(
            "undata-geo/G00202000",
            "Statistical Sub-Saharan",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="wikidataId/Q15")
            ],
        )
        resolver = _make_resolver(
            {
                "wikidataId/Q15": africa,
                "m49/202": sub_saharan_sub,
                "undata-geo/G00202000": stat_agg,
            },
            names={"africa": ["wikidataId/Q15"]},
        )

        result = cast(
            list[EntityRecord],
            resolver.within("Africa", entity_type="geo.region"),
        )

        ids = {e.entity_id for e in result}
        # geo.subregion node must NOT be returned when filtering for geo.region
        assert "m49/202" not in ids
        # The true geo.region statistical aggregate is returned
        assert "undata-geo/G00202000" in ids

    def test_geo_hierarchy_preference_picks_subregion_type(self) -> None:
        """A non-m49/ entity_id with entity_type=geo.subregion is recognized as a hierarchy node."""
        # Canonical sub-region: non-m49/ id, typed geo.subregion
        canonical_sub = _subregion(
            "canonical/western_europe",
            "Western Europe",
            relations=[],
        )
        # Same-named statistical aggregate typed geo.region
        stat_twin = _region(
            "undata-geo/G00130000",
            "Western Europe",
            relations=[],
        )
        child = _country(
            "country/DEU",
            "Germany",
            relations=[
                RelationRecord(
                    relation_type="contained_in", target_id="canonical/western_europe"
                )
            ],
        )
        resolver = _make_resolver(
            {
                "canonical/western_europe": canonical_sub,
                "undata-geo/G00130000": stat_twin,
                "country/DEU": child,
            },
            names={
                "western europe": ["canonical/western_europe", "undata-geo/G00130000"]
            },
        )

        # Must resolve without AmbiguousResolutionError — type is the sole criterion
        result = cast(list[EntityRecord], resolver.within("Western Europe"))
        ids = {e.entity_id for e in result}
        assert "country/DEU" in ids

    def test_empty_containment_returns_empty_list(self) -> None:
        africa = _region("wikidataId/Q15", "Africa")
        resolver = _make_resolver(
            {"wikidataId/Q15": africa},
            names={"africa": ["wikidataId/Q15"]},
        )

        result = resolver.within("Africa")

        assert result == []

    def test_closed_resolver_raises_runtime_error(self) -> None:
        africa = _region("wikidataId/Q15", "Africa")
        resolver = _make_resolver(
            {"wikidataId/Q15": africa},
            names={"africa": ["wikidataId/Q15"]},
        )
        resolver.close()

        with pytest.raises(RuntimeError, match="closed"):
            resolver.within("Africa")


# ---------------------------------------------------------------------------
# Unit: within() — container not surfaced (C8)
# ---------------------------------------------------------------------------


class TestWithinContainerNotSurfaced:
    def test_back_edge_does_not_surface_container(self) -> None:
        """A child with a back-edge pointing to the container must NOT include
        the container in results.  The visited set is seeded with the container
        to prevent this (back-edge deduplication).
        """
        africa = _region("wikidataId/Q15", "Africa")
        # Child has a back-edge pointing at the container (cycle / back-ref)
        weird_child = _region(
            "m49/weird",
            "Weird Region",
            relations=[
                RelationRecord(
                    relation_type="contained_in", target_id="wikidataId/Q15"
                ),
                # back-edge: also contained_in itself (simulates a back-pointer)
                RelationRecord(
                    relation_type="contained_in", target_id="wikidataId/Q15"
                ),
            ],
        )
        resolver = _make_resolver(
            {"wikidataId/Q15": africa, "m49/weird": weird_child},
            names={"africa": ["wikidataId/Q15"]},
        )

        result = cast(list[EntityRecord], resolver.within("Africa"))

        ids = {e.entity_id for e in result}
        # Container itself must never appear in results
        assert "wikidataId/Q15" not in ids
        # The child itself should appear
        assert "m49/weird" in ids

    def test_container_with_self_referential_child_excluded(self) -> None:
        """Container is excluded even when a descendant has a back-edge to it."""
        container = _region("container/ROOT", "Root")
        # child_a points to container AND is a child itself
        child_a = _region(
            "child/A",
            "Child A",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="container/ROOT")
            ],
        )
        # grandchild has back-edge to the root container
        grandchild = _region(
            "child/B",
            "Child B (grandchild with back-edge)",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="child/A"),
                RelationRecord(
                    relation_type="contained_in", target_id="container/ROOT"
                ),
            ],
        )
        resolver = _make_resolver(
            {
                "container/ROOT": container,
                "child/A": child_a,
                "child/B": grandchild,
            },
            names={"root": ["container/ROOT"]},
        )

        result = cast(list[EntityRecord], resolver.within("Root"))

        ids = {e.entity_id for e in result}
        assert "container/ROOT" not in ids
        assert "child/A" in ids
        assert "child/B" in ids


# ---------------------------------------------------------------------------
# Unit: within() — as_of temporal filter
# ---------------------------------------------------------------------------


class TestWithinAsOf:
    def test_as_of_none_means_today(self) -> None:
        """``as_of=None`` filters edges to today, as ``group()`` does.

        Inverts the earlier "None returns all edges" contract on purpose: an
        expired edge drops out by default and returns with a past ``as_of``.
        """
        africa = _region("wikidataId/Q15", "Africa")
        current = _region(
            "m49/new",
            "New Region",
            relations=[
                RelationRecord(
                    relation_type="contained_in",
                    target_id="wikidataId/Q15",
                    valid_from="1990-01-01",
                )
            ],
        )
        # Expired containment edge
        old_child = _region(
            "m49/old",
            "Old Region",
            relations=[
                RelationRecord(
                    relation_type="contained_in",
                    target_id="wikidataId/Q15",
                    valid_from="1950-01-01",
                    valid_until="1990-01-01",
                )
            ],
        )
        resolver = _make_resolver(
            {"wikidataId/Q15": africa, "m49/new": current, "m49/old": old_child},
            names={"africa": ["wikidataId/Q15"]},
        )

        default = _ids(resolver.within("Africa"))
        historic = _ids(resolver.within("Africa", as_of="1980-01-01"))

        assert default == _ids(resolver.within("Africa", as_of=None))
        assert default == ["m49/new"]
        assert historic == ["m49/old"]

    def test_as_of_date_filters_out_expired_edge(self) -> None:
        africa = _region("wikidataId/Q15", "Africa")
        old_child = _region(
            "m49/old",
            "Old Region",
            relations=[
                RelationRecord(
                    relation_type="contained_in",
                    target_id="wikidataId/Q15",
                    valid_from="1950-01-01",
                    valid_until="1990-01-01",
                )
            ],
        )
        resolver = _make_resolver(
            {"wikidataId/Q15": africa, "m49/old": old_child},
            names={"africa": ["wikidataId/Q15"]},
        )

        assert resolver.within("Africa", as_of="1950-01-01") == [old_child]
        assert resolver.within("Africa", as_of="1990-01-01") == []


# ---------------------------------------------------------------------------
# Unit: within() — records are loaded only for the output
# ---------------------------------------------------------------------------


class _CountingStore(MockEntityStore):
    """MockEntityStore that records every ID passed to ``bulk_get_entities``."""

    def __init__(
        self,
        entities: dict[str, EntityRecord],
        names: dict[str, list[str]],
    ) -> None:
        super().__init__(entities=entities, names=names)
        self.requested: Counter[str] = Counter()
        self.calls = 0
        self.reads: list[set[str]] = []

    def bulk_get_reverse_relations(
        self,
        target_ids: Collection[str],
        relation_type: str,
        *,
        as_of: date | None = None,
    ) -> dict[str, list[str]]:
        self.reads.append(set(target_ids))
        return super().bulk_get_reverse_relations(
            target_ids, relation_type, as_of=as_of
        )

    def bulk_get_entities(self, entity_ids: list[str]) -> dict[str, EntityRecord]:
        self.calls += 1
        self.requested.update(entity_ids)
        return super().bulk_get_entities(entity_ids)

    def entity_types_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        return {
            eid: self._entities[eid].entity_type
            for eid in entity_ids & self._entities.keys()
        }

    def user_relations(self, relation_type: str) -> list[tuple[str, RelationRecord]]:
        return [
            (eid, link)
            for eid, record in self._entities.items()
            for link in record.relations
            if link.relation_type == relation_type
        ]

    def codes_by_id(self, entity_ids: set[str], system: str) -> dict[str, str]:
        return {
            eid: code
            for eid in entity_ids & self._entities.keys()
            if (code := self._entities[eid].code(system)) is not None
        }


def _contained_in(*targets: str) -> list[RelationRecord]:
    return [RelationRecord(relation_type="contained_in", target_id=t) for t in targets]


class TestWithinHydration:
    @staticmethod
    def _make_oceania() -> tuple[Resolver, _CountingStore]:
        """Continent -> subregions -> countries, with Guam also under the USA."""
        oceania = EntityRecord(
            entity_id="wikidataId/Q55643",
            entity_type="geo.continent",
            canonical_name="Oceania",
            canonical_name_norm="oceania",
        )
        entities = {
            "wikidataId/Q55643": oceania,
            "m49/057": _subregion(
                "m49/057", "Micronesia", _contained_in("wikidataId/Q55643")
            ),
            "m49/053": _subregion(
                "m49/053",
                "Australia and New Zealand",
                _contained_in("wikidataId/Q55643"),
            ),
            "country/AUS": _country(
                "country/AUS", "Australia", _contained_in("m49/053")
            ),
            "country/USA": _country(
                "country/USA", "United States", _contained_in("m49/057")
            ),
            "country/GUM": _country(
                "country/GUM", "Guam", _contained_in("m49/057", "country/USA")
            ),
            "admin1/AU-NSW": EntityRecord(
                entity_id="admin1/AU-NSW",
                entity_type="geo.admin1",
                canonical_name="New South Wales",
                canonical_name_norm="new south wales",
                relations=_contained_in("country/AUS"),
            ),
        }
        store = _CountingStore(entities, names={"oceania": ["wikidataId/Q55643"]})
        return _resolver_for_store(store), store

    @pytest.mark.parametrize(
        ("entity_type", "expected"),
        [
            (
                None,
                [
                    "admin1/AU-NSW",
                    "country/AUS",
                    "country/GUM",
                    "country/USA",
                    "m49/053",
                    "m49/057",
                ],
            ),
            ("geo.country", ["country/AUS", "country/GUM", "country/USA"]),
        ],
    )
    def test_only_the_output_is_hydrated(
        self, entity_type: str | None, expected: list[str]
    ) -> None:
        resolver, store = self._make_oceania()
        store.requested.clear()
        store.calls = 0
        store.reads.clear()

        assert _ids(resolver.within("Oceania", entity_type=entity_type)) == expected
        assert store.requested == Counter(expected)
        assert store.calls == 1
        # One read fetches the links into a whole level.
        countries = {"country/AUS", "country/GUM", "country/USA"}
        assert any(countries <= read for read in store.reads)

        codes = resolver.within("Oceania", entity_type=entity_type, to="iso3")
        assert codes == [None] * len(expected)
        assert store.calls == 1


# ---------------------------------------------------------------------------
# One edge rule for within(), its entity_type filter and parent_ids
# ---------------------------------------------------------------------------


class _GraphStore(MockEntityStore):
    """Store with links in both directions that records the nodes walked down."""

    def __init__(
        self, nodes: dict[str, tuple[str, list[str]]], *, lists_types: bool
    ) -> None:
        super().__init__(
            entities={
                node: EntityRecord(
                    entity_id=node,
                    entity_type=entity_type,
                    canonical_name=node,
                    canonical_name_norm=node,
                    relations=_contained_in(*parents),
                )
                for node, (entity_type, parents) in nodes.items()
            }
        )
        self._lists_types = lists_types
        self.walked: set[str] = set()

    def get_relations(
        self, entity_id: str, relation_type: str | None = None
    ) -> list[str]:
        return [r.target_id for r in self._entities[entity_id].relations]

    def get_reverse_relations(
        self, target_id: str, relation_type: str, *, as_of: date | None = None
    ) -> list[str]:
        self.walked.add(target_id)
        return super().get_reverse_relations(target_id, relation_type, as_of=as_of)

    def list_entities_by_type(self, entity_type: str) -> list[EntityRecord]:
        if not self._lists_types:
            return []
        return [e for e in self._entities.values() if e.entity_type == entity_type]

    def relation_targets(
        self, entity_ids: Collection[str], relation_type: str
    ) -> set[str]:
        return {
            target
            for eid in entity_ids & self._entities.keys()
            for target in self.get_relations(eid, relation_type)
        }


def _within_parent(
    store: EntityStore, container: str, *, max_depth: int | None = None
) -> list[str]:
    """Return the entities that ``parent_ids=[container]`` keeps."""
    kept = GeoContainmentConstraint(max_depth=max_depth).apply(
        make_query("no such name"),
        ResolutionContext(parent_ids=[container]),
        [
            Candidate.model_construct(entity_id=eid, constraint_outcomes=[])
            for eid in sorted(store.all_entity_ids())
        ],
        store,
        NullTraceSink(),
    )
    return [candidate.entity_id for candidate in kept]


@pytest.mark.parametrize("lists_types", [True, False])
def test_country_below_an_administrative_area_is_found(lists_types: bool) -> None:
    store = _GraphStore(
        {
            "region": ("geo.region", []),
            "sovereign": ("geo.country", ["region"]),
            "overseas": ("geo.admin1", ["sovereign"]),
            "territory": ("geo.country", ["overseas"]),
            "direct": ("geo.country", ["sovereign"]),
            "province": ("geo.admin1", ["sovereign"]),
            "village": ("geo.admin2", ["province"]),
            # A place in an EU outermost region has its own link to the union.
            "commune": ("geo.admin2", ["direct", "region"]),
            "outside": ("geo.admin2", ["direct"]),
        },
        lists_types=lists_types,
    )
    resolver = _resolver_for_store(store)

    assert _ids(resolver.within("region", entity_type="geo.country")) == [
        "sovereign",
        "territory",
    ]
    # Areas with no country below them are not walked when that is known.
    assert ("province" in store.walked) is not lists_types
    everything = [
        "commune",
        "overseas",
        "province",
        "sovereign",
        "territory",
        "village",
    ]
    assert _ids(resolver.within("region")) == everything
    assert _within_parent(store, "region") == everything
    assert _ids(resolver.within("sovereign", entity_type="geo.country")) == [
        "direct",
        "territory",
    ]


@pytest.mark.parametrize("lists_types", [True, False])
def test_within_its_filter_and_parent_ids_agree_on_any_graph(lists_types: bool) -> None:
    """Random graphs with cycles, territories and areas between countries."""
    types = ["geo.country", "geo.country", "geo.admin1", "geo.region", "geo.subregion"]
    random = Random(116)
    for _ in range(60):
        names = [f"n{i}" for i in range(9)]
        nodes = {
            name: (random.choice(types), random.sample(names, random.randint(0, 3)))
            for name in names
        }
        store = _GraphStore(nodes, lists_types=lists_types)
        resolver = _resolver_for_store(store)
        for container in names:
            for max_depth in (None, 1, 2, 3):
                found = _ids(resolver.within(container, max_depth=max_depth))
                case = (nodes, container, max_depth)
                assert found == _within_parent(store, container, max_depth=max_depth), (
                    case
                )
                for entity_type in (
                    ["geo.country"],
                    ["geo.admin1"],
                    ["geo.country", "geo.region"],
                ):
                    filtered = resolver.within(
                        container, entity_type=entity_type, max_depth=max_depth
                    )
                    assert _ids(filtered) == [
                        eid for eid in found if nodes[eid][0] in entity_type
                    ], (*case, entity_type)


# ---------------------------------------------------------------------------
# Integration tests (gated — skip if containment data not available)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def geo_containment_resolver():  # type: ignore[no-untyped-def]
    from resolvekit import Resolver as PublicResolver

    r = PublicResolver.from_modules(
        module_ids=[
            "geo.countries",
            "geo.regions",
            "geo.continents",
            "geo.continental_unions",
        ]
    )
    yield r
    r.close()


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
def test_within_africa_countries_iso3(geo_containment_resolver) -> None:  # type: ignore[no-untyped-def]
    """Africa contains approximately 54 countries (ISO3 pivot)."""
    result = geo_containment_resolver.within(
        "Africa", entity_type="geo.country", to="iso3"
    )
    assert isinstance(result, list)
    codes = [c for c in result if c is not None]
    assert len(codes) >= 50, f"Expected ~54 African countries, got {len(codes)}"


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
def test_within_to_equals_the_pivot_of_each_record(geo_containment_resolver) -> None:  # type: ignore[no-untyped-def]
    for name in ("Africa", "Americas", "Europe"):
        records = geo_containment_resolver.within(name)
        for to in ("name", "iso2", "iso3", "numeric", "flag", "continent", "name:fr"):
            assert geo_containment_resolver.within(name, to=to) == [
                record.to(to) for record in records
            ], (name, to)


@pytest.mark.integration
@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="Bundled geo pack lacks geographic containment data",
)
def test_within_europe_records(geo_containment_resolver) -> None:  # type: ignore[no-untyped-def]
    """Europe within returns EntityRecords (no to= pivot)."""
    result = cast(
        list[EntityRecord],
        geo_containment_resolver.within("Europe", entity_type="geo.country"),
    )
    assert len(result) > 0
    assert all(isinstance(e, EntityRecord) for e in result)
    assert all(e.entity_type == "geo.country" for e in result)


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
def test_within_eastern_africa_multihop(geo_containment_resolver) -> None:  # type: ignore[no-untyped-def]
    """Eastern Africa (minted m49 sub-region) resolves and returns countries via multi-hop."""
    result = geo_containment_resolver.within(
        "Eastern Africa", entity_type="geo.country", to="iso3"
    )
    codes = [c for c in result if c is not None]
    # Eastern Africa has ~20 countries (Kenya, Tanzania, Uganda, etc.)
    assert len(codes) > 5, f"Expected >5 Eastern African countries, got {len(codes)}"
    assert "KEN" in codes


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
def test_within_americas_dedup(geo_containment_resolver) -> None:  # type: ignore[no-untyped-def]
    """Americas: countries reachable via multiple paths are returned exactly once."""
    result = cast(
        list[EntityRecord],
        geo_containment_resolver.within("Americas", entity_type="geo.country"),
    )
    entity_ids = [e.entity_id for e in result]
    # No duplicates
    assert len(entity_ids) == len(set(entity_ids)), (
        "Duplicate entities returned from within(Americas)"
    )
    assert len(result) > 0


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
def test_within_south_america(geo_containment_resolver) -> None:  # type: ignore[no-untyped-def]
    """South America (continent Q18, reuse edge) returns non-empty country set."""
    result = geo_containment_resolver.within(
        "South America", entity_type="geo.country", to="iso3"
    )
    codes = [c for c in result if c is not None]
    assert len(codes) > 0, (
        "within('South America') returned no countries; reuse edge may be missing"
    )
    # Brazil must be there
    assert "BRA" in codes


# ---------------------------------------------------------------------------
# Integration: geo-hierarchy disambiguation (m49 vs undata statistical twins)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
def test_within_western_europe_prefers_m49(geo_containment_resolver) -> None:  # type: ignore[no-untyped-def]
    """Western Europe resolves to the m49/155 node (not the undata twin) and returns countries."""
    result = geo_containment_resolver.within(
        "Western Europe", entity_type="geo.country", to="iso3"
    )
    codes = [c for c in result if c is not None]
    assert len(codes) > 0, "within('Western Europe') returned no countries"
    # Germany and France are canonical Western Europe members
    assert "DEU" in codes or "FRA" in codes, (
        f"Expected DEU or FRA in Western Europe, got {codes!r}"
    )


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
def test_within_northern_africa_prefers_m49(geo_containment_resolver) -> None:  # type: ignore[no-untyped-def]
    """Northern Africa resolves to the m49 node (not undata twin) and returns countries."""
    result = geo_containment_resolver.within(
        "Northern Africa", entity_type="geo.country", to="iso3"
    )
    codes = [c for c in result if c is not None]
    assert len(codes) > 0, "within('Northern Africa') returned no countries"
    # Egypt and Morocco are Northern Africa members
    assert any(c in codes for c in ("EGY", "MAR")), (
        f"Expected EGY or MAR in Northern Africa, got {codes!r}"
    )


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
def test_within_central_africa_prefers_m49(geo_containment_resolver) -> None:  # type: ignore[no-untyped-def]
    """Central Africa resolves to the m49 node (not undata twin) and returns countries."""
    result = geo_containment_resolver.within(
        "Central Africa", entity_type="geo.country", to="iso3"
    )
    codes = [c for c in result if c is not None]
    assert len(codes) > 0, "within('Central Africa') returned no countries"


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
def test_within_europe_subregion_filter(geo_containment_resolver) -> None:  # type: ignore[no-untyped-def]
    """within("Europe", entity_type="geo.subregion") returns sub-regions including m49/155 (Western Europe)."""
    result = cast(
        list[EntityRecord],
        geo_containment_resolver.within("Europe", entity_type="geo.subregion"),
    )
    ids = {e.entity_id for e in result}
    assert len(ids) >= 1, f"Expected at least one geo.subregion in Europe, got {ids!r}"
    assert "m49/155" in ids, (
        f"Expected m49/155 (Western Europe) in geo.subregion results for Europe, got {ids!r}"
    )
    assert all(e.entity_type == "geo.subregion" for e in result), (
        "All returned entities should have entity_type='geo.subregion'"
    )


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
@pytest.mark.parametrize(
    ("container", "entity_type"),
    [("Europe", None), ("Europe", "geo.country"), ("Eastern Europe", "geo.country")],
)
def test_within_dissolved_states_only_with_past_as_of(  # type: ignore[no-untyped-def]
    geo_containment_resolver, container: str, entity_type: str | None
) -> None:
    """Default within() lists current members; a past as_of adds CSK, DDR, YUG."""
    dissolved = {"country/CSK", "country/DDR", "country/YUG"}
    if container == "Eastern Europe":
        dissolved = {"country/CSK", "country/DDR"}
    default = set(
        _ids(geo_containment_resolver.within(container, entity_type=entity_type))
    )
    historic = set(
        _ids(
            geo_containment_resolver.within(
                container, entity_type=entity_type, as_of="1980-01-01"
            )
        )
    )
    assert not dissolved & default
    assert dissolved <= historic
    assert "country/CZE" in default


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
def test_within_eu_returns_member_states(geo_containment_resolver) -> None:  # type: ignore[no-untyped-def]
    """Territories stay out, and the members are those on the date."""
    resolver = geo_containment_resolver
    for as_of, count in ((None, 27), ("2018-01-01", 28)):
        group = resolver.group("EU", as_of=as_of)
        assert len(group.countries()) == count
        for container in ("EU", "EuropeanUnion", resolver.entity("EU"), group):
            for options in ({}, {"entity_type": "geo.country"}, {"recursive": False}):
                result = resolver.within(container, as_of=as_of, **options)
                assert _ids(result) == group.countries()
        # A group keeps its own date.
        assert _ids(resolver.within(group)) == group.countries()
    assert "country/PYF" in _ids(resolver.within("France"))


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
def test_within_tells_a_group_from_the_region_it_defines(  # type: ignore[no-untyped-def]
    geo_containment_resolver,
) -> None:
    """The name of a region reaches its geography, and the ID of a group its members."""
    resolver = geo_containment_resolver
    group = resolver.group("Africa", source="UN")
    assert _ids(resolver.within(group.id, max_depth=1)) == group.members()
    assert _ids(resolver.within(group, entity_type="geo.country")) == group.countries()
    africa = _ids(resolver.within("Africa"))
    assert africa == _ids(resolver.within("wikidataId/Q15"))
    assert "m49/014" in africa
    # Geography goes back further than the list that defines the region.
    assert resolver.within("Africa", as_of="1950-01-01")


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
@pytest.mark.parametrize(
    "ask",
    [
        lambda r, text, context: r.resolve(text, context=context).entity_id,
        lambda r, text, context: r.bulk(
            values=[text],
            context=ResolutionContext(**context),
            to="iso3",
            on_missing="null",
        )[0],
        lambda r, text, context: next(
            (e.entity_id for e in r.parse(text, context=context).entities), None
        ),
        lambda r, text, context: r.snap(
            query=text, candidates=[text], context=context, to="iso3"
        ),
    ],
    ids=["resolve", "bulk", "parse", "snap"],
)
@pytest.mark.filterwarnings("error::UserWarning")
def test_every_call_reads_the_members_of_a_parent_group(  # type: ignore[no-untyped-def]
    geo_containment_resolver, ask
) -> None:
    def entity(text: str, **context: object) -> object:
        return ask(geo_containment_resolver, text, context)

    eu = {"parent_ids": ["EuropeanUnion"]}
    assert entity("Germany", **eu) is not None
    assert entity("United Kingdom", **eu) is None
    assert entity("United Kingdom", **eu, as_of=date(2018, 1, 1)) is not None
    with pytest.raises(GroupCoverageError):
        entity("Germany", **eu, as_of=date(1950, 1, 1))
    # An organization in the packs has this name too.
    named = {"parent_ids": ["European Union"]}
    assert entity("Germany", **named) is not None
    assert entity("United Kingdom", **named) is None
    assert geo_containment_resolver.within("European Union") == (
        geo_containment_resolver.within("EuropeanUnion")
    )
    # No record in the packs stands for this group.
    group = {"parent_ids": ["groups/UN.M49.Africa"]}
    assert entity("Kenya", **group) is not None
    assert entity("Germany", **group) is None
    # suggest() does not filter by context, so it accepts any date.
    early = {**eu, "as_of": date(1950, 1, 1)}
    # Several publishers have a group with the second name.
    for context in (early, {"parent_ids": ["East Asia and Pacific"]}):
        assert geo_containment_resolver.suggest("Germany", context=context)


@pytest.mark.integration
def test_a_record_that_contains_nothing_gives_way_to_the_group_with_its_name() -> None:
    from resolvekit import Resolver as PublicResolver

    # The organization packs have records with these names. "OSCE" is also an ID.
    modules = [
        "geo.countries",
        "geo.regions",
        "geo.continents",
        "geo.continental_unions",
        "org.channels",
        "org.lenders",
        "org.providers",
    ]
    with PublicResolver.from_modules(module_ids=modules) as resolver:
        for name in ("WTO", "OSCE", "Council of Europe", "Arab League"):
            countries = resolver.group(name).countries()
            assert set(countries) <= set(_ids(resolver.within(name)))
        georgia = resolver.resolve(
            "Georgia", context={"parent_ids": ["Council of Europe"]}
        )
        assert georgia.entity_id == "country/GEO"
        # A record of an ILO group has the name of this region too.
        for name, region in (
            ("Africa", "wikidataId/Q15"),
            ("Western Europe", "m49/155"),
        ):
            assert resolver.within(name) == resolver.within(region)
        assert "country/ITA" not in _ids(resolver.within("Western Europe"))


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
def test_within_and_parent_ids_agree_on_every_bundled_container(  # type: ignore[no-untyped-def]
    geo_containment_resolver, monkeypatch
) -> None:
    from functools import cache
    from types import SimpleNamespace

    from resolvekit.core.groups import shipped_groups

    # The constraint ignores validity dates, so it also accepts states that
    # within() leaves out because their link has ended.
    dissolved = {
        "m49/029": {"country/ANT"},
        "m49/039": {"country/YUG"},
        "m49/151": {"country/CSK", "country/DDR"},
        "m49/419": {"country/ANT"},
        "wikidataId/Q46": {"country/CSK", "country/DDR", "country/YUG"},
        "wikidataId/Q828": {"country/ANT"},
    }

    store = geo_containment_resolver.store_for("geo")
    monkeypatch.setattr(store, "get_relations", cache(store.get_relations))
    entity_ids = {entity_id for _, entity_id in store.iter_names()}
    containers = {
        parent
        for entity_id in entity_ids
        for parent in store.get_relations(entity_id, "contained_in")
        if store.get_entity(parent) is not None
    }
    assert len(containers) > 200
    groups = {group.id: group for group in geo_containment_resolver.groups()}
    containers |= groups.keys()
    containers |= {
        entity_id for group in shipped_groups().groups for entity_id in group.entities
    }
    countries = {
        entity_id
        for entity_id in entity_ids
        if (record := store.get_entity(entity_id)) is not None
        and record.entity_type == "geo.country"
    }

    query = SimpleNamespace(normalized=SimpleNamespace(normalized=""))
    differences = {}
    constraint = GeoContainmentConstraint().with_groups(
        geo_containment_resolver._runner.groups
    )
    for container in containers:
        kept = constraint.apply(
            query,  # type: ignore[arg-type]  # only the normalized text is read
            ResolutionContext(parent_ids=[container]),
            [
                Candidate.model_construct(entity_id=eid, constraint_outcomes=[])
                for eid in countries
            ],
            store,
            NullTraceSink(),
        )
        within = _ids(geo_containment_resolver.within(container))
        if container in groups:
            assert set(groups[container].countries()) <= set(within)
        difference = {c.entity_id for c in kept} ^ (countries & set(within))
        if difference:
            differences[container] = difference
    assert differences == dissolved


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
def test_resolve_scoped_to_a_union_leaves_out_territories(  # type: ignore[no-untyped-def]
    geo_containment_resolver,
) -> None:
    def scoped(name: str, parent: str) -> str | None:
        return geo_containment_resolver.resolve(
            name, context={"parent_ids": [parent]}
        ).entity_id

    assert scoped("French Polynesia", "EuropeanUnion") is None
    assert scoped("French Polynesia", "country/FRA") == "country/PYF"
    assert scoped("Germany", "EuropeanUnion") == "country/DEU"


def _custom_pack(
    tmp_path: Path, records: list[dict[str, str]], links: list[tuple[str, str]]
) -> Path:
    """Write a pack of the user with ``contained_in`` links."""
    from resolvekit import Resolver as PublicResolver

    path = tmp_path / "teams"
    with PublicResolver.from_records(
        records, namespace="teams", id="id", name="name", cache=False, warm=False
    ) as built:
        shutil.copytree(built._selection.bases[0].load_path, path)
    with closing(sqlite3.connect(path / "entities.sqlite")) as db, db:
        db.executemany(
            "INSERT INTO relations (entity_id, relation_type, target_id)"
            " VALUES (?, 'contained_in', ?)",
            links,
        )
    return path


def _with_bundled(path: Path) -> Resolver:
    from resolvekit import Resolver as PublicResolver
    from resolvekit.core.module_registry import get_module_path

    modules = ("geo.countries", "geo.continents", "geo.regions")
    return PublicResolver.from_datapacks(
        datapack_paths=[*map(get_module_path, modules), path], warm=False
    )


@pytest.mark.integration
def test_an_alias_for_a_bundled_record_changes_no_other_name() -> None:
    from resolvekit import Resolver as PublicResolver

    rows = [
        {"name": "North America", "alias": "North America"},
        {"name": "Federated States of Micronesia", "alias": "Micronesia"},
        {"name": "Africa", "alias": "Our South"},
    ]
    names = ["North America", "Micronesia", "Africa"]

    def ask(resolver: Resolver, name: str) -> object:
        return resolver.within(name, entity_type="geo.country", to="iso3")

    # Without the regions, "Micronesia" is the country.
    for modules in ([], ["geo.continents", "geo.regions"]):
        with (
            PublicResolver.from_modules(
                module_ids=["geo.countries", *modules], warm=False
            ) as bundled,
            bundled.augment(
                rows, link_on=["name"], add_aliases="alias", cache=False
            ) as resolver,
        ):
            for name in names:
                assert ask(resolver, name) == ask(bundled, name)
            if modules:
                assert ask(resolver, "Our South") == ask(resolver, "Africa") != []


@pytest.mark.integration
def test_a_country_search_does_not_depend_on_earlier_calls(tmp_path: Path) -> None:
    """The pack links a country that it does not hold, through an ID that none holds."""
    sites = [{"id": f"s{i}", "name": f"Site {i}"} for i in range(600)]
    path = _custom_pack(
        tmp_path,
        [{"id": "area", "name": "Sales area"}, {"id": "net", "name": "Sites"}, *sites],
        [
            ("country/FRA", "teams/unknown"),
            ("teams/unknown", "teams/area"),
            *((f"teams/s{i}", "teams/net") for i in range(600)),
        ],
    )
    with _with_bundled(path) as resolver:
        for _ in range(2):
            found = resolver.within("Sales area", entity_type="geo.country")
            assert _ids(found) == ["country/FRA"]
            # The unknown ID is walked and is not in the result.
            for options in ({}, {"to": "name"}, {"to": "iso3"}, {"to": "dcid"}):
                assert len(resolver.within("Sales area", **options)) == 1
            assert resolver.within("Sites", entity_type="geo.country") == []


@pytest.mark.integration
def test_a_name_in_your_own_data_means_your_record_if_it_contains_anything(
    tmp_path: Path,
) -> None:
    """The packs have a region, a group or a country with each of these names."""
    records = {
        "wto": "World Trade Organization",
        "na": "North America",
        "af": "Africa",
        "as": "Asia",
        "sub": "Eastern Sales",
        "nothing1": "Europe",
        "nothing2": "NATO",
        "nothing3": "South America",
        "nothing4": "America",
        "a1": "Oceania",
        "a2": "Oceania",
        "shop": "Shop",
    }
    path = _custom_pack(
        tmp_path,
        [{"id": key, "name": name} for key, name in records.items()],
        [
            ("teams/shop", "teams/wto"),
            ("country/FRA", "teams/na"),
            ("country/BRA", "teams/af"),
            ("country/JPN", "teams/sub"),
            ("teams/sub", "teams/as"),
            ("country/FRA", "teams/a1"),
            ("country/DEU", "teams/a2"),
        ],
    )
    with closing(sqlite3.connect(path / "entities.sqlite")) as db, db:
        db.execute(
            "INSERT INTO relations (entity_id, relation_type, target_id)"
            " VALUES ('country/DEU', 'member_of', 'teams/af')"
        )
        db.execute(
            "INSERT INTO relations (entity_id, relation_type, target_id, valid_until)"
            " VALUES ('country/KEN', 'contained_in', 'teams/na', '2020-01-01')"
        )
    with _with_bundled(path) as resolver:

        def check(name: str, inside: set[str], as_of: str | None = None) -> None:
            """Compare the two calls on a few countries."""
            found = _ids(resolver.within(name, entity_type="geo.country", as_of=as_of))
            some = {"France", "Germany", "Japan", "Canada", "Kenya", "Brazil"}
            records = {text: resolver.entity(text).entity_id for text in some}
            context = {"parent_ids": [name], "as_of": as_of}
            resolved = {
                text
                for text in some
                if resolver.resolve(text, context=context).entity_id == records[text]
            }
            assert {t for t in some if records[t] in found} == resolved == inside

        assert _ids(resolver.within("World Trade Organization")) == ["teams/shop"]
        check("World Trade Organization", set())
        for one in ("North America", "teams/na"):
            check(one, {"France"})
            check(one, {"France", "Kenya"}, "2019-12-31")
        for one in ("Africa", "teams/af"):
            check(one, {"Germany", "Brazil"})
        for one in ("Asia", "teams/as"):
            check(one, {"Japan"})
        # A record with nothing in it leaves its name to the packs.
        check("Europe", {"France", "Germany"})
        check("NATO", {"France", "Germany", "Canada"})
        check("South America", {"Brazil"})
        assert resolver.within("America") == resolver.within("country/USA")
        with pytest.raises(AmbiguousResolutionError):
            resolver.within("Oceania")
        with pytest.warns(UserWarning, match="Oceania"):
            kept = resolver.resolve("France", context={"parent_ids": ["Oceania"]})
        assert kept.entity_id is None


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
@pytest.mark.parametrize(
    ("name", "count", "extra"),
    [
        # The record of these contains too little, or no country at all.
        ("North America", 41, set()),
        ("World", 248, set()),
        ("Central Europe", 13, set()),
        ("Eastern Europe and Central Asia", 21, set()),
        # Kosovo and Taiwan are in the region, and the UN's list leaves them out.
        ("Europe", 52, {"country/XKS"}),
        ("Asia", 51, {"country/TWN"}),
    ],
)
def test_the_name_of_a_region_follows_group(  # type: ignore[no-untyped-def]
    geo_containment_resolver, name, count, extra
) -> None:
    resolver = geo_containment_resolver
    found = _ids(resolver.within(name, entity_type="geo.country"))
    assert len(found) == count
    assert set(found) - set(resolver.group(name).countries()) == extra
    assert set(resolver.group(name).countries()) <= set(found)
    scope = {"parent_ids": [name]}
    for entity_id in ("country/MEX", "country/XKS", "country/TWN", "country/DEU"):
        record = resolver.entity(entity_id)
        result = resolver.resolve(record.canonical_name, context=scope)
        assert (result.entity_id == entity_id) is (entity_id in found)


@pytest.mark.skipif(
    not _GEO_PACK_HAS_CONTAINMENT,
    reason="geo pack does not include containment data",
)
@pytest.mark.integration
def test_the_name_of_a_region_and_its_id_can_differ(geo_containment_resolver) -> None:  # type: ignore[no-untyped-def]
    resolver = geo_containment_resolver

    def count(container: str, **options: object) -> int:
        return len(resolver.within(container, entity_type="geo.country", **options))

    assert count("wikidataId/Q49") == count("Northern America") == 5
    # The list of the UN starts later than the links of the region.
    assert count("wikidataId/Q49", as_of="1980-01-01") == 5
    with pytest.raises(GroupCoverageError):
        count("North America", as_of="1980-01-01")
    # Several publishers use these names. A place in the packs answers if it can.
    with pytest.raises(AmbiguousGroupError):
        resolver.group("South Asia")
    assert count("South Asia") == count("m49/034") == 9
    kept = resolver.resolve("Iran", context={"parent_ids": ["South Asia"]})
    assert kept.entity_id == "country/IRN"
    for name in ("Middle East and North Africa", "Arab States"):
        with pytest.raises(AmbiguousGroupError):
            resolver.within(name)
    # No group has these names, so they stand for the region in the packs.
    for name, size, inside in (
        ("Afrique", 60, "country/KEN"),
        ("Oceania excluding Australia and New Zealand", 18, "country/FJI"),
    ):
        assert count(name) == size
        for entity_id in ("country/KEN", "country/FJI"):
            record = resolver.entity(entity_id)
            result = resolver.resolve(
                record.canonical_name, context={"parent_ids": [name]}
            )
            assert (result.entity_id == entity_id) is (entity_id == inside)
    # "America" is also a name of the United States.
    assert resolver.within("America") == resolver.within("country/USA")
    kept = resolver.resolve("Mexico", context={"parent_ids": ["America"]})
    assert kept.entity_id is None


@pytest.mark.integration
def test_an_ordinary_place_does_not_load_the_groups(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from resolvekit import Resolver as PublicResolver
    from resolvekit.core import groups
    from resolvekit.core.linking.containment import PLACE_TYPES

    with PublicResolver.auto() as resolver:
        # The types of ordinary places are the types that no group has.
        entities = {e for g in groups.shipped_groups().groups for e in g.entities}
        entities |= {group.id for group in groups.shipped_groups().groups}
        types = resolver._runner.entity_types_by_id(entities)
        assert types
        assert PLACE_TYPES.isdisjoint(types.values())

        def fail() -> None:
            raise AssertionError("the groups were loaded")

        monkeypatch.setattr(groups, "shipped_groups", fail)
        for parent in ("wikidataId/Q15", "country/USA"):
            result = resolver.resolve("Kenya", context={"parent_ids": [parent]})
            # An error in the pipeline is a status.
            assert result.status.value != "error"
            assert resolver.within(parent)
        assert resolver.within("France")
