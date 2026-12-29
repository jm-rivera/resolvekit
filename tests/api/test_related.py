"""Tests for Resolver.related() and Resolver.diagnostics.unresolved_relations().

Unit tests use MockEntityStore + PipelineRunner (no bundled data).
Integration tests marked @pytest.mark.integration require the bundled geo pack.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date
from typing import cast

import pytest

import resolvekit
from resolvekit.core.api import Resolver
from resolvekit.core.engine import HybridRouter, MultiPackRunner, PipelineRunner
from resolvekit.core.engine.decision import ThresholdDecisionPolicy
from resolvekit.core.errors import (
    AmbiguousGroupError,
    AmbiguousResolutionError,
    EntityNotFoundError,
    ResolutionError,
    UnknownCodeSystemError,
    UnknownOutputError,
)
from resolvekit.core.explain import NullTraceSink
from resolvekit.core.model import (
    EntityRecord,
    RelationRecord,
    ResolutionStatus,
)
from resolvekit.core.model.entity import CodeRecord, NameRecord
from resolvekit.packs.geo import GeoPack
from resolvekit.packs.org import OrgPack
from tests.conftest import MockEntityStore

_DEFAULT_POLICY = ThresholdDecisionPolicy(
    confidence_threshold=0.8, min_gap=0.1, gap_inclusive=True
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_resolver(
    entities: dict[str, EntityRecord],
    *,
    names: dict[str, list[str]] | None = None,
    pack_id: str = "geo",
    resolver_type: type[Resolver] = Resolver,
) -> Resolver:
    """Build a test resolver backed by a MockEntityStore.

    *pack_id* must be non-None for lookup_name_exact to work (StoreView skips
    stores whose pack_id is None).
    """
    store = MockEntityStore(entities=entities, names=names or {})
    runner = PipelineRunner(
        trace_sink=NullTraceSink(),
        store=store,
        sources=[],
        decision_policy=_DEFAULT_POLICY,
        pack_id=pack_id,
    )
    return resolver_type(runner=runner)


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


def _region(entity_id: str, name: str) -> EntityRecord:
    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.region",
        canonical_name=name,
        canonical_name_norm=name.lower(),
    )


def test_reference_and_date_error_order(monkeypatch: pytest.MonkeyPatch) -> None:
    resolver = _make_resolver({})
    reads: list[str] = []

    def get_entity(entity_id: str) -> None:
        reads.append(entity_id)

    monkeypatch.setattr(resolver.store_for_domain("geo"), "get_entity", get_entity)

    with pytest.raises(EntityNotFoundError, match="no entity found for id"):
        resolver.related("missing/id", as_of="invalid")
    assert reads == ["missing/id"]

    reads.clear()
    with pytest.raises(ValueError, match="as_of"):
        resolver.within("missing/id", as_of="invalid")
    assert not reads


def test_reference_entry_points_use_subclass_overrides() -> None:
    child = _country(
        "country/NEW",
        "Child",
        relations=[
            RelationRecord(relation_type="contained_in", target_id="region/parent")
        ],
    )
    parent = _region("region/parent", "Parent")
    source = _country(
        "country/SRC",
        "Source",
        relations=[
            RelationRecord(relation_type="contained_in", target_id=parent.entity_id),
            RelationRecord(relation_type="contained_in", target_id="missing/id"),
        ],
    )

    class CustomResolver(Resolver):
        def _resolve_entity_arg(self, entity_or_id: str | EntityRecord) -> EntityRecord:
            assert entity_or_id == "custom-source"
            return source

        def _resolve_container(self, container: str | EntityRecord) -> EntityRecord:
            assert container == "custom-container"
            return parent

    resolver = _make_resolver(
        {parent.entity_id: parent, child.entity_id: child},
        resolver_type=CustomResolver,
    )

    assert resolver.related("custom-source") == [parent]
    assert [
        edge["target_id"]
        for edge in resolver.diagnostics.unresolved_relations("custom-source")
    ] == ["missing/id"]
    assert resolver.within("custom-container") == [child]


@pytest.mark.parametrize(
    ("hierarchy_types", "selected"),
    [
        (frozenset({"geo.region"}), "region/parent"),
        (frozenset({"geo.country"}), "country/parent"),
        (frozenset({"geo.continent"}), None),
        (frozenset({"geo.region", "geo.country"}), None),
    ],
)
def test_exact_alias_ambiguity_and_container_preference(
    hierarchy_types: frozenset[str],
    selected: str | None,
) -> None:
    class CustomResolver(Resolver):
        _GEO_HIERARCHY_TYPES = hierarchy_types

    country = _country("country/parent", "Country")
    region = _region("region/parent", "Region")
    children = {
        parent.entity_id: _country(
            f"{parent.entity_id}/child",
            "Child",
            relations=[
                RelationRecord(relation_type="contained_in", target_id=parent.entity_id)
            ],
        )
        for parent in (country, region)
    }
    owners = [country.entity_id, region.entity_id]
    names = {"alias": owners, "gone": ["country/gone"]}
    resolver = _make_resolver(
        {record.entity_id: record for record in (country, region, *children.values())},
        names=names,
        resolver_type=CustomResolver,
    )

    for lookup in (resolver.related, resolver.diagnostics.unresolved_relations):
        with pytest.raises(AmbiguousResolutionError) as exc_info:
            lookup("ALIAS")
        assert [
            (c.pack_id, c.entity_id, c.confidence) for c in exc_info.value.candidates
        ] == [("geo", entity_id, None) for entity_id in owners]
        assert exc_info.value.hint is not None
        assert all(entity_id in exc_info.value.hint for entity_id in owners)

    if selected is None:
        with pytest.raises(AmbiguousResolutionError):
            resolver.within("ALIAS")
    else:
        assert resolver.within("ALIAS") == [children[selected]]

    names["alias"] = [country.entity_id]
    for lookup in (resolver.related, resolver.diagnostics.unresolved_relations):
        assert lookup("ALIAS") == []
    assert resolver.within("ALIAS") == [children[country.entity_id]]

    for lookup in (resolver.related, resolver.within):
        with pytest.raises(EntityNotFoundError):
            lookup("GONE")


def test_relation_pivot_validation_preserves_discovery_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class CustomResolver(Resolver):
        _NON_SCALAR_PIVOTS = frozenset({"aliases", "sku"})

    resolver = _make_resolver({}, resolver_type=CustomResolver)
    code_reads: list[str] = []

    def code_systems(_runner: PipelineRunner) -> frozenset[str]:
        code_reads.append("code_systems")
        return frozenset({"sku"})

    monkeypatch.setattr(
        PipelineRunner, "available_code_systems", property(code_systems)
    )

    for lookup, expected_reads in ((resolver.related, 0), (resolver.within, 1)):
        with pytest.raises(TypeError):
            lookup("missing/id", to=cast(str, []), as_of="invalid")
        assert len(code_reads) == expected_reads
        code_reads.clear()

        with pytest.raises(UnknownOutputError):
            lookup("missing/id", to="name:", as_of="invalid")
        assert len(code_reads) == expected_reads
        code_reads.clear()

        with pytest.raises(UnknownCodeSystemError):
            lookup("missing/id", to="unknown", as_of="invalid")
        assert len(code_reads) == (2 if lookup == resolver.related else 1)
        code_reads.clear()

    with pytest.raises(UnknownCodeSystemError, match="sku"):
        resolver.related("missing/id", to="sku")
    with pytest.raises(EntityNotFoundError, match="missing/id"):
        resolver.within("missing/id", to="sku")


# ---------------------------------------------------------------------------
# Unit: related() — input modes
# ---------------------------------------------------------------------------


class TestRelatedInputModes:
    def test_entity_record_input_resolves_known_target(self) -> None:
        europe = _region("region/EUR", "Europe")
        france = _country(
            "country/FRA",
            "France",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="region/EUR")
            ],
        )
        resolver = _make_resolver({"region/EUR": europe, "country/FRA": france})

        result = resolver.related(france, relation="contained_in")

        assert len(result) == 1
        assert isinstance(result[0], EntityRecord)
        assert result[0].entity_id == "region/EUR"

    def test_string_entity_id_input(self) -> None:
        europe = _region("region/EUR", "Europe")
        france = _country(
            "country/FRA",
            "France",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="region/EUR")
            ],
        )
        resolver = _make_resolver({"region/EUR": europe, "country/FRA": france})

        result = cast(
            list[EntityRecord], resolver.related("country/FRA", relation="contained_in")
        )

        assert len(result) == 1
        assert result[0].entity_id == "region/EUR"

    def test_exact_canonical_name_input(self) -> None:
        europe = _region("region/EUR", "Europe")
        france = _country(
            "country/FRA",
            "France",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="region/EUR")
            ],
        )
        # names dict keys must be lowercased to match the lookup
        resolver = _make_resolver(
            {"region/EUR": europe, "country/FRA": france},
            names={"france": ["country/FRA"]},
        )

        result = cast(
            list[EntityRecord], resolver.related("France", relation="contained_in")
        )

        assert len(result) == 1
        assert result[0].entity_id == "region/EUR"


# ---------------------------------------------------------------------------
# Unit: related() — error cases
# ---------------------------------------------------------------------------


class TestRelatedErrorCases:
    def test_unknown_string_raises_entity_not_found_error(self) -> None:
        resolver = _make_resolver({})

        with pytest.raises(EntityNotFoundError):
            resolver.related("NoSuchPlaceXYZ")

    def test_near_miss_raises_not_fuzzy_guessed(self) -> None:
        # "Westeurop" is a near-miss for "Western Europe" but must NOT fuzzy-match.
        europe = _region("region/EUR", "Europe")
        resolver = _make_resolver(
            {"region/EUR": europe},
            names={"europe": ["region/EUR"]},
        )

        with pytest.raises(EntityNotFoundError):
            resolver.related("Westeurop")

    def test_ambiguous_name_raises_ambiguous_resolution_error(self) -> None:
        # Two entities share the same name (as seen by the exact-name index).
        entity_a = _region("region/A", "Ambiguous")
        entity_b = _region("region/B", "Ambiguous")
        resolver = _make_resolver(
            {"region/A": entity_a, "region/B": entity_b},
            names={"ambiguous": ["region/A", "region/B"]},
        )

        with pytest.raises(AmbiguousResolutionError):
            resolver.related("Ambiguous")

    def test_closed_resolver_raises_runtime_error(self) -> None:
        france = _country("country/FRA", "France")
        resolver = _make_resolver({"country/FRA": france})
        resolver.close()

        with pytest.raises(RuntimeError, match="closed"):
            resolver.related(france)


# ---------------------------------------------------------------------------
# Unit: related() — edge filtering
# ---------------------------------------------------------------------------


class TestRelatedEdgeFiltering:
    def test_omits_unresolvable_targets(self) -> None:
        # "WesternEurope" is not in the store — must be omitted, not fuzzy-guessed.
        europe = _region("region/EUR", "Europe")
        france = _country(
            "country/FRA",
            "France",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="region/EUR"),
                RelationRecord(relation_type="contained_in", target_id="WesternEurope"),
            ],
        )
        resolver = _make_resolver({"region/EUR": europe, "country/FRA": france})

        result = cast(list[EntityRecord], resolver.related(france))

        entity_ids = [e.entity_id for e in result]
        assert "region/EUR" in entity_ids
        assert "WesternEurope" not in entity_ids
        # Only the resolvable target is returned.
        assert len(result) == 1

    def test_relation_filter(self) -> None:
        nato = _region("groups/NATO", "NATO")
        europe = _region("region/EUR", "Europe")
        germany = _country(
            "country/DEU",
            "Germany",
            relations=[
                RelationRecord(relation_type="member_of", target_id="groups/NATO"),
                RelationRecord(relation_type="contained_in", target_id="region/EUR"),
            ],
        )
        resolver = _make_resolver(
            {"groups/NATO": nato, "region/EUR": europe, "country/DEU": germany}
        )

        contained = cast(
            list[EntityRecord], resolver.related(germany, relation="contained_in")
        )
        members = cast(
            list[EntityRecord], resolver.related(germany, relation="member_of")
        )

        assert [e.entity_id for e in contained] == ["region/EUR"]
        assert [e.entity_id for e in members] == ["groups/NATO"]

    def test_empty_relations_returns_empty_list(self) -> None:
        france = _country("country/FRA", "France")
        resolver = _make_resolver({"country/FRA": france})

        result = resolver.related(france)

        assert result == []


# ---------------------------------------------------------------------------
# Unit: related() — as_of temporal filtering
# ---------------------------------------------------------------------------


class TestRelatedTemporalFiltering:
    def _make_eu_resolver(self) -> tuple[Resolver, EntityRecord, EntityRecord]:
        eu = _region("groups/EU", "European Union")
        germany = _country(
            "country/DEU",
            "Germany",
            relations=[
                RelationRecord(
                    relation_type="member_of",
                    target_id="groups/EU",
                    valid_from="1958-01-01",
                    valid_until=None,
                )
            ],
        )
        resolver = _make_resolver({"groups/EU": eu, "country/DEU": germany})
        return resolver, germany, eu

    def test_as_of_active(self) -> None:
        resolver, germany, _ = self._make_eu_resolver()

        result = cast(
            list[EntityRecord],
            resolver.related(germany, relation="member_of", as_of=date(2025, 1, 1)),
        )

        assert len(result) == 1
        assert result[0].entity_id == "groups/EU"

    def test_as_of_before_valid_from(self) -> None:
        resolver, germany, _ = self._make_eu_resolver()

        result = resolver.related(germany, relation="member_of", as_of=date(1950, 1, 1))

        assert result == []

    def test_as_of_after_valid_until(self) -> None:
        eu = _region("groups/EU", "European Union")
        uk = _country(
            "country/GBR",
            "United Kingdom",
            relations=[
                RelationRecord(
                    relation_type="member_of",
                    target_id="groups/EU",
                    valid_from="1973-01-01",
                    valid_until="2020-02-01",
                )
            ],
        )
        resolver = _make_resolver({"groups/EU": eu, "country/GBR": uk})

        after = resolver.related(uk, relation="member_of", as_of="2020-02-01")
        assert after == []

        before = cast(
            list[EntityRecord],
            resolver.related(uk, relation="member_of", as_of="1973-01-01"),
        )
        assert len(before) == 1
        assert before[0].entity_id == "groups/EU"

    def test_as_of_none_returns_all_edges(self) -> None:
        # A closed membership (valid_until set) should still be returned when as_of=None.
        eu = _region("groups/EU", "European Union")
        uk = _country(
            "country/GBR",
            "United Kingdom",
            relations=[
                RelationRecord(
                    relation_type="member_of",
                    target_id="groups/EU",
                    valid_from="1973-01-01",
                    valid_until="2020-02-01",
                )
            ],
        )
        resolver = _make_resolver({"groups/EU": eu, "country/GBR": uk})

        result = resolver.related(uk, relation="member_of")

        assert len(result) == 1


# ---------------------------------------------------------------------------
# Unit: related() — to= pivot
# ---------------------------------------------------------------------------


class TestRelatedToPivot:
    def test_to_returns_code_strings(self) -> None:
        france = _country(
            "country/FRA",
            "France",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="region/EUR")
            ],
            codes=[CodeRecord(system="iso3", value="FRA", value_norm="fra")],
        )
        europe_with_code = EntityRecord(
            entity_id="region/EUR",
            entity_type="geo.region",
            canonical_name="Europe",
            canonical_name_norm="europe",
            codes=[CodeRecord(system="iso3", value="EUR", value_norm="eur")],
        )
        resolver = _make_resolver(
            {"region/EUR": europe_with_code, "country/FRA": france}
        )

        result = resolver.related(france, relation="contained_in", to="iso3")

        assert result == ["EUR"]

    def test_non_scalar_to_raises_unknown_code_system_error(self) -> None:
        france = _country("country/FRA", "France")
        resolver = _make_resolver({"country/FRA": france})

        with pytest.raises(UnknownCodeSystemError):
            resolver.related(france, to="aliases")

    def test_unknown_to_raises_unknown_code_system_error(self) -> None:
        france = _country("country/FRA", "France")
        resolver = _make_resolver({"country/FRA": france})

        with pytest.raises(UnknownCodeSystemError):
            resolver.related(france, to="no_such_system_xyz")

    def test_name_lang_pivot_returns_localized_names(self) -> None:
        # Europe has a French name; the region entity doesn't — expect [None].
        europe_fr = EntityRecord(
            entity_id="region/EUR",
            entity_type="geo.region",
            canonical_name="Europe",
            canonical_name_norm="europe",
            names=[
                NameRecord(
                    value="Europe",
                    value_norm="europe",
                    kind="canonical",
                    lang="en",
                    is_preferred=True,
                ),
                NameRecord(
                    value="Europe",
                    value_norm="europe",
                    kind="canonical",
                    lang="fr",
                    is_preferred=True,
                ),
            ],
        )
        other_region = EntityRecord(
            entity_id="region/OTH",
            entity_type="geo.region",
            canonical_name="Other",
            canonical_name_norm="other",
            # No French name record — pivot must return None, not raise.
        )
        france = _country(
            "country/FRA",
            "France",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="region/EUR"),
                RelationRecord(relation_type="contained_in", target_id="region/OTH"),
            ],
        )
        resolver = _make_resolver(
            {
                "region/EUR": europe_fr,
                "region/OTH": other_region,
                "country/FRA": france,
            }
        )

        result = resolver.related(france, relation="contained_in", to="name:fr")

        # region/EUR has a French name; region/OTH doesn't → None.
        assert result == ["Europe", None]

    def test_aliases_pivot_still_raises_unknown_code_system_error(self) -> None:
        france = _country("country/FRA", "France")
        resolver = _make_resolver({"country/FRA": france})

        with pytest.raises(UnknownCodeSystemError):
            resolver.related(france, to="aliases")

    def test_iso3_pivot_still_works_as_scalar(self) -> None:
        europe_with_code = EntityRecord(
            entity_id="region/EUR",
            entity_type="geo.region",
            canonical_name="Europe",
            canonical_name_norm="europe",
            codes=[CodeRecord(system="iso3", value="EUR", value_norm="eur")],
        )
        france = _country(
            "country/FRA",
            "France",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="region/EUR")
            ],
        )
        resolver = _make_resolver(
            {"region/EUR": europe_with_code, "country/FRA": france}
        )

        result = resolver.related(france, relation="contained_in", to="iso3")

        assert result == ["EUR"]


# ---------------------------------------------------------------------------
# Unit: related() — dedup
# ---------------------------------------------------------------------------


class TestRelatedDedup:
    def test_dedup_preserves_first_seen_edge_order(self) -> None:
        # Two edges that both resolve to the same entity_id — only first kept.
        europe = _region("region/EUR", "Europe")
        france = _country(
            "country/FRA",
            "France",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="region/EUR"),
                RelationRecord(relation_type="also_in", target_id="region/EUR"),
            ],
        )
        resolver = _make_resolver({"region/EUR": europe, "country/FRA": france})

        result = cast(list[EntityRecord], resolver.related(france))

        assert len(result) == 1
        assert result[0].entity_id == "region/EUR"


# ---------------------------------------------------------------------------
# Unit: unresolved_relations()
# ---------------------------------------------------------------------------


class TestUnresolvedRelations:
    def test_returns_dicts_for_dangling_targets(self) -> None:
        france = _country(
            "country/FRA",
            "France",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="WesternEurope"),
                RelationRecord(relation_type="contained_in", target_id="Earth"),
                RelationRecord(relation_type="contained_in", target_id="WesternEurope"),
            ],
        )
        resolver = _make_resolver({"country/FRA": france})

        result = resolver.diagnostics.unresolved_relations(france)

        assert [d["target_id"] for d in result] == [
            "WesternEurope",
            "Earth",
            "WesternEurope",
        ]
        # Each dict has the documented keys.
        for d in result:
            assert set(d.keys()) == {
                "relation_type",
                "target_id",
                "valid_from",
                "valid_until",
            }

    def test_excludes_resolvable_targets(self) -> None:
        europe = _region("region/EUR", "Europe")
        france = _country(
            "country/FRA",
            "France",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="region/EUR"),
                RelationRecord(relation_type="contained_in", target_id="WesternEurope"),
            ],
        )
        resolver = _make_resolver({"region/EUR": europe, "country/FRA": france})

        result = resolver.diagnostics.unresolved_relations(france)

        # Only the dangling edge is reported.
        assert len(result) == 1
        assert result[0]["target_id"] == "WesternEurope"

    def test_relation_filter_honored(self) -> None:
        france = _country(
            "country/FRA",
            "France",
            relations=[
                RelationRecord(relation_type="contained_in", target_id="WesternEurope"),
                RelationRecord(relation_type="member_of", target_id="SomeMissingGroup"),
            ],
        )
        resolver = _make_resolver({"country/FRA": france})

        result = resolver.diagnostics.unresolved_relations(
            france, relation="contained_in"
        )

        assert len(result) == 1
        assert result[0]["relation_type"] == "contained_in"

    def test_closed_resolver_raises_runtime_error(self) -> None:
        france = _country("country/FRA", "France")
        resolver = _make_resolver({"country/FRA": france})
        resolver.close()

        with pytest.raises(RuntimeError, match="closed"):
            resolver.diagnostics.unresolved_relations(france)

    def test_no_as_of_filter_returns_expired_edges(self) -> None:
        # Expired edges (valid_until in the past) must be reported — no as_of filter.
        france = _country(
            "country/FRA",
            "France",
            relations=[
                RelationRecord(
                    relation_type="member_of",
                    target_id="MissingOldGroup",
                    valid_from="1950-01-01",
                    valid_until="1990-01-01",
                )
            ],
        )
        resolver = _make_resolver({"country/FRA": france})

        result = resolver.diagnostics.unresolved_relations(france)

        assert len(result) == 1
        assert result[0]["valid_until"] == "1990-01-01"

    def test_dict_keys_include_temporal_fields(self) -> None:
        france = _country(
            "country/FRA",
            "France",
            relations=[
                RelationRecord(
                    relation_type="contained_in",
                    target_id="WesternEurope",
                    valid_from="2000-01-01",
                    valid_until="2010-01-01",
                )
            ],
        )
        resolver = _make_resolver({"country/FRA": france})

        result = resolver.diagnostics.unresolved_relations(france)

        assert result[0]["valid_from"] == "2000-01-01"
        assert result[0]["valid_until"] == "2010-01-01"


# ---------------------------------------------------------------------------
# Guard: RelationRecord not in public __all__
# ---------------------------------------------------------------------------


def test_relation_record_not_in_public_all() -> None:
    assert "RelationRecord" not in resolvekit.__all__, (
        "RelationRecord must not appear in resolvekit.__all__ — "
        "it is an internal type not part of the stable public API"
    )


# ---------------------------------------------------------------------------
# Accepted references: entity IDs and stored names
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def bundled() -> Iterator[Resolver]:
    with Resolver.auto() as resolver:
        yield resolver


@pytest.mark.integration
def test_every_id_without_a_slash_is_accepted(bundled: Resolver) -> None:
    ids = {
        entity_id
        for domain in bundled.domains
        for _, entity_id in bundled.store_for_domain(domain).iter_names()
        if "/" not in entity_id
    }
    assert {"European_Investment_Bank", "EuropeanUnion"} <= ids

    for entity_id in ids:
        bundled.related(entity_id, relation="none")
        bundled.within(entity_id, recursive=False)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("name", "entity_id"),
    [
        ("Weißrussland", "country/BLR"),
        ("  Weißrussland ", "country/BLR"),
        ("🇩🇰", "wikidataId/Q756617"),
    ],
)
def test_stored_names_are_accepted(
    bundled: Resolver, name: str, entity_id: str
) -> None:
    assert bundled.related(name) == bundled.related(entity_id)
    assert bundled.within(name) == bundled.within(entity_id)


@pytest.mark.parametrize("name", ["", "   ", "...", "🇿🇿"])
def test_unfindable_name_raises_not_found(bundled: Resolver, name: str) -> None:
    for lookup in (bundled.related, bundled.within):
        with pytest.raises(EntityNotFoundError):
            lookup(name)


@pytest.mark.parametrize("name", ["AT&T Inc.", "R/GA"])
def test_name_is_found_by_the_pack_key(name: str) -> None:
    with Resolver.from_records(
        [{"id": "1", "name": name}], name="name", id="id", domain="org"
    ) as resolver:
        assert resolver.related(name) == []
        assert resolver.within(name) == []


def test_entity_id_wins_over_a_name_with_the_same_text() -> None:
    by_id = _region("Union", "By ID")
    by_name = _region("region/other", "Union")
    child = _country(
        "country/NEW",
        "Child",
        relations=[RelationRecord(relation_type="contained_in", target_id="Union")],
    )
    resolver = _make_resolver(
        {r.entity_id: r for r in (by_id, by_name, child)},
        names={"union": [by_name.entity_id]},
    )

    assert resolver.within("Union") == [child]
    assert resolver.within("union") == []


@pytest.mark.integration
def test_every_exact_owner_of_a_name_is_ambiguous() -> None:
    """The two records store this name under different keys."""
    name = "Joint United Nations Programme on HIV/AIDS"
    with Resolver.from_modules(
        module_ids=["org.channels", "org.institutions"]
    ) as resolver:
        for lookup in (
            resolver.related,
            resolver.within,
            resolver.diagnostics.unresolved_relations,
        ):
            with pytest.raises(AmbiguousResolutionError) as exc_info:
                lookup(name)
            owners = {c.entity_id for c in exc_info.value.candidates}
            assert owners == {"org/oecd:channel:41110", "org/oecd:provider:971"}


# ---------------------------------------------------------------------------
# Several packs: one ID in two packs, and a store that fails
# ---------------------------------------------------------------------------


class _Store(MockEntityStore):
    """A store that indexes names as the packs do and can start to fail."""

    broken = False
    listing_broken = False

    def __init__(self, *records: EntityRecord) -> None:
        names: dict[str, list[str]] = {}
        for record in records:
            for key in {
                record.canonical_name.casefold(),
                record.canonical_name.casefold().replace("&", "and"),
            }:
                names.setdefault(key, []).append(record.entity_id)
        super().__init__(entities={r.entity_id: r for r in records}, names=names)

    def _check(self) -> None:
        if self.broken:
            raise sqlite3.OperationalError("disk I/O error")

    def get_entity(self, entity_id: str) -> EntityRecord | None:
        self._check()
        return super().get_entity(entity_id)

    def lookup_name_exact(
        self, value_norm: str, name_kinds: set[str] | None = None
    ) -> list[str]:
        self._check()
        return super().lookup_name_exact(value_norm, name_kinds)

    def list_entities_by_type(self, entity_type: str) -> list[EntityRecord]:
        if self.listing_broken:
            raise sqlite3.OperationalError("disk I/O error")
        return [e for e in self._entities.values() if e.entity_type == entity_type]

    def get_relations_as_of(
        self, entity_id: str, relation_type: str, as_of: date
    ) -> list[str]:
        record = self.get_entity(entity_id)
        relations = record.relations if record is not None else []
        return [r.target_id for r in relations if r.relation_type == relation_type]


def _record(
    entity_id: str, name: str, *targets: str, entity_type: str = "geo.region"
) -> EntityRecord:
    return EntityRecord(
        entity_id=entity_id,
        entity_type=entity_type,
        canonical_name=name,
        canonical_name_norm=name.casefold(),
        relations=[
            RelationRecord(relation_type=relation, target_id=target)
            for target in targets
            for relation in ("contained_in", "member_of")
        ],
    )


def _two_packs(geo: _Store, org: _Store) -> Resolver:
    return Resolver(
        runner=MultiPackRunner(
            router=HybridRouter(packs=["geo", "org"]),
            packs={"geo": GeoPack(), "org": OrgPack()},
            stores={"geo": geo, "org": org},
        ),
        warm=False,
    )


@pytest.fixture
def shared_id() -> Resolver:
    """Both packs hold ``shared/one``, and each has its own links to and from it."""
    return _two_packs(
        _Store(
            _record("shared/one", "Rockies", "shared/two"),
            _record("shared/two", "Geo target"),
            _record("geo/child", "Geo child", "shared/one"),
        ),
        _Store(
            _record("shared/one", "North & South", "shared/two", entity_type="org.igo"),
            _record("shared/two", "Org target", entity_type="org.igo"),
            _record("org/child", "Org child", "shared/one", entity_type="org.igo"),
        ),
    )


def _records(result: list[EntityRecord] | list[str | None]) -> list[EntityRecord]:
    return cast(list[EntityRecord], result)


def test_name_keeps_its_pack(shared_id: Resolver) -> None:
    for name, target, child, other_child in (
        ("Rockies", "Geo target", "geo/child", "org/child"),
        ("North & South", "Org target", "org/child", "geo/child"),
    ):
        assert shared_id.related(name, to="name") == [target]
        assert [e.entity_id for e in _records(shared_id.within(name))] == [child]
        assert shared_id.group(name).members() == [child]
        assert other_child not in shared_id.group(name).members()
        assert [group.name for group in shared_id.groups(member=child)] == [name]
        assert shared_id.group(target).members() == ["shared/one"]


def test_record_keeps_its_pack(shared_id: Resolver) -> None:
    for domain, target, child in (
        ("geo", "Geo target", "geo/child"),
        ("org", "Org target", "org/child"),
    ):
        assert (shared_id.entity("geo/child", domain=domain) is None) == (
            domain == "org"
        )
        record = shared_id.entity("shared/one", domain=domain)
        assert record is not None
        assert shared_id.related(record, to="name") == [target]
        assert [e.entity_id for e in _records(shared_id.within(record))] == [child]


def test_id_in_two_packs_is_ambiguous(shared_id: Resolver) -> None:
    for lookup in (
        shared_id.entity,
        shared_id.related,
        shared_id.within,
        shared_id.diagnostics.unresolved_relations,
        lambda text: shared_id.groups(member=text),
    ):
        with pytest.raises(AmbiguousResolutionError) as exc_info:
            lookup("shared/one")
        assert [(c.pack_id, c.entity_id) for c in exc_info.value.candidates] == [
            ("geo", "shared/one"),
            ("org", "shared/one"),
        ]

    with pytest.raises(AmbiguousGroupError) as ambiguous:
        shared_id.group("shared/one")
    assert set(ambiguous.value.calls) == {
        'group("Rockies")',
        'group("North & South")',
    }
    for pack in ("geo", "org"):
        group = shared_id.group("shared/one", source=pack)
        assert group.members() == [f"{pack}/child"]


def test_name_shared_by_one_id_in_two_packs_is_ambiguous() -> None:
    resolver = _two_packs(
        _Store(_record("shared/one", "Union")),
        _Store(_record("shared/one", "Union", entity_type="org.igo")),
    )
    for lookup in (resolver.related, resolver.within):
        with pytest.raises(AmbiguousResolutionError):
            lookup("Union")


def test_container_id_in_two_packs_prefers_the_geographic_node() -> None:
    child = _record("geo/child", "Child", "shared/one")
    resolver = _two_packs(
        _Store(_record("shared/one", "Asia", entity_type="geo.continent"), child),
        _Store(_record("shared/one", "Registry", entity_type="org.igo")),
    )
    assert resolver.within("shared/one") == [child]
    with pytest.raises(AmbiguousResolutionError):
        resolver.related("shared/one")


def test_country_filter_reads_the_links_of_every_pack() -> None:
    """Only the second pack links the country to an area of its own."""

    resolver = _two_packs(
        _Store(_record("country/FRA", "France", entity_type="geo.country")),
        _Store(
            _record("my/outer", "Outer"),
            _record("my/inner", "Inner", "my/outer"),
            _record("country/FRA", "France", "my/inner", entity_type="geo.country"),
        ),
    )

    def ids(**options: str) -> list[str]:
        return [e.entity_id for e in _records(resolver.within("my/outer", **options))]

    assert ids() == ["country/FRA", "my/inner"]
    assert ids(entity_type="geo.country") == ["country/FRA"]


def test_country_filter_survives_an_unrelated_failing_store() -> None:
    other = _Store(_record("org/one", "One", entity_type="org.igo"))
    resolver = _two_packs(
        _Store(
            _record("region", "Region"),
            _record("country/FRA", "France", "region", entity_type="geo.country"),
        ),
        other,
    )
    region = resolver.entity("region")
    assert region is not None
    other.listing_broken = True
    found = resolver.within(region, entity_type="geo.country")
    assert [e.entity_id for e in _records(found)] == ["country/FRA"]


@pytest.mark.parametrize("broken", ["geo", "org"])
def test_failing_store(broken: str) -> None:
    """A failing store matters only when it may hold what was asked for."""
    stores = {
        pack: _Store(
            _record(f"{pack}/group", f"{pack} union"),
            _record(f"{pack}/member", f"{pack} member", f"{pack}/group"),
        )
        for pack in ("geo", "org")
    }
    resolver = _two_packs(stores["geo"], stores["org"])
    stores[broken].broken = True
    healthy = "org" if broken == "geo" else "geo"

    group = stores[healthy].get_entity(f"{healthy}/group")
    assert resolver.entity(f"{healthy}/group") == group
    assert resolver.related(f"{healthy}/member") == [group]

    # The failing store may hold links to any group, so no group can be opened.
    for lookup in (resolver.group, lambda text: resolver.groups(member=text)):
        for text in (f"{broken}/group", f"{broken} union", f"{healthy} union"):
            with pytest.raises(ResolutionError) as exc_info:
                lookup(text)
            assert exc_info.value.status == ResolutionStatus.ERROR
    for text in (f"{broken}/group", f"{broken} union"):
        for lookup in (resolver.related, resolver.within):
            with pytest.raises(sqlite3.OperationalError):
                lookup(text)
    with pytest.raises(sqlite3.OperationalError):
        resolver.entity(f"{broken}/group")
    # A name may have another exact owner in the failing store.
    with pytest.raises(sqlite3.OperationalError):
        resolver.related(f"{healthy} member")
