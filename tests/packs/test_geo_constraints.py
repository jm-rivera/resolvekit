"""The filters of the geo domain: types, dates, and the area around a place."""

from datetime import date

import pytest

from resolvekit._core.model import EntityRecord, RelationRecord, ResolutionContext
from resolvekit._packs.geo import GeoPack
from resolvekit._packs.geo.constraints import GeoContainmentConstraint
from resolvekit._shared.constraints import TypeConstraint
from tests.conftest import MockEntityStore, single_pack_runner


class _Store(MockEntityStore):
    def get_relations(self, entity_id, relation_type=None):
        entity = self._entities.get(entity_id)
        return [
            link.target_id
            for link in (entity.relations if entity else ())
            if link.relation_type == relation_type
        ]


def _record(entity_id, entity_type, *parents, **fields):
    return EntityRecord(
        entity_id=entity_id,
        entity_type=entity_type,
        canonical_name=entity_id,
        canonical_name_norm=entity_id.lower(),
        relations=[
            RelationRecord(relation_type="contained_in", target_id=parent)
            for parent in parents
        ],
        **fields,
    )


def _kept(constraint, store, **context):
    asked = ResolutionContext(**context)
    assert constraint.is_active(asked)
    return constraint.keep(asked, store.all_entity_ids(), store)


def _store(*records):
    return _Store(entities={record.entity_id: record for record in records})


_GEO = {constraint.name: constraint for constraint in GeoPack().constraints}


def test_a_filter_that_is_not_asked_for_is_not_active():
    asked = ResolutionContext()
    assert not any(constraint.is_active(asked) for constraint in _GEO.values())


@pytest.mark.parametrize(
    ("asked", "kept"),
    [
        # Data Commons stores Tokyo as an admin1 and Paris as an admin2.
        ("geo.city", {"geo.city", *(f"geo.admin{i}" for i in range(1, 6))}),
        ("geo.continental_union", {"geo.continental_union", "geo.organization"}),
        # Georgia is a country, and the US state is none.
        ("geo.country", {"geo.country"}),
        ("geo.admin1", {"geo.admin1"}),
    ],
)
def test_geo_types_accept_the_types_that_such_places_are_stored_as(asked, kept):
    types = {
        "geo.city",
        *(f"geo.admin{i}" for i in range(1, 6)),
        "geo.continental_union",
        "geo.country",
        "geo.organization",
        "geo.region",
    }
    store = _store(*(_record(kind, kind) for kind in types))
    assert _kept(_GEO["geo_type_constraint"], store, entity_types={asked}) == kept
    assert _kept(TypeConstraint("strict"), store, entity_types={asked}) == {asked}


def test_a_record_is_valid_from_its_first_day_until_the_day_before_its_last():
    store = _store(
        _record("always", "geo.country"),
        _record(
            "once",
            "geo.country",
            valid_from=date(1990, 1, 1),
            valid_until=date(1992, 1, 1),
        ),
    )
    for day, kept in (
        (date(1989, 12, 31), {"always"}),
        (date(1990, 1, 1), {"always", "once"}),
        (date(1991, 12, 31), {"always", "once"}),
        (date(1992, 1, 1), {"always"}),
    ):
        assert _kept(_GEO["geo_temporal_constraint"], store, as_of=day) == kept


def test_containment_follows_every_parent_and_ends_on_cycles():
    store = _store(
        _record("village", "geo.city", "ward"),
        _record("ward", "geo.admin3", "village", "district"),
        _record("district", "geo.admin2", "country"),
        _record("country", "geo.country"),
        _record("elsewhere", "geo.city", "other"),
    )
    constraint = GeoContainmentConstraint()
    assert _kept(constraint, store, parent_ids=["country"]) == {
        "village",
        "ward",
        "district",
    }
    assert _kept(constraint, store, parent_ids=["unknown"]) == set()


def test_territory_does_not_inherit_the_regions_of_its_sovereign():
    store = _store(
        _record("hagatna", "geo.city", "guam"),
        _record("guam", "geo.country", "micronesia", "usa"),
        _record("ohio", "geo.admin1", "usa"),
        _record("usa", "geo.country", "north_america"),
        _record("north_america", "geo.region"),
        _record("micronesia", "geo.subregion"),
    )

    def kept(*parent_ids):
        return _kept(GeoContainmentConstraint(), store, parent_ids=list(parent_ids))

    assert kept("north_america") == {"usa", "ohio"}
    assert kept("micronesia") == {"guam", "hagatna"}
    # Each parent is judged alone, so a country beside a region keeps its territory.
    assert kept("north_america", "usa") == {"usa", "ohio", "guam", "hagatna"}
    assert kept("usa") == {"ohio", "guam", "hagatna"}


def test_constraints_read_a_shipped_group_from_the_catalogue():
    """The store has no link to the EU except those a user adds."""

    def record(entity_id, *links):
        return EntityRecord(
            entity_id=entity_id,
            entity_type=(
                "geo.country" if entity_id.startswith("country/") else "geo.city"
            ),
            canonical_name=entity_id,
            canonical_name_norm=entity_id.lower(),
            relations=[
                RelationRecord(
                    relation_type=relation, target_id=target, valid_until=until
                )
                for relation, target, until in links
            ],
        )

    store = _Store(
        entities={
            entity.entity_id: entity
            for entity in (
                record("country/FRA"),
                record("country/GBR"),
                record("country/PYF", ("contained_in", "country/FRA", None)),
                record("city/paris", ("contained_in", "country/FRA", None)),
                record("city/papeete", ("contained_in", "country/PYF", None)),
                record("city/linked", ("contained_in", "EuropeanUnion", None)),
                record("city/member", ("member_of", "EuropeanUnion", None)),
                record("city/former", ("member_of", "EuropeanUnion", "2020-01-01")),
            )
        }
    )
    groups = single_pack_runner(store=store, pack=GeoPack()).groups
    constraint = GeoContainmentConstraint().with_groups(groups)

    members = {"country/FRA", "city/member"}
    former = {"country/GBR", "city/former"}
    below = {"city/paris", "city/linked"}
    parent = {"parent_ids": ["EuropeanUnion"]}
    assert _kept(constraint, store, **parent) == members | below
    assert (
        _kept(constraint, store, **parent, as_of=date(2018, 1, 1))
        == members | below | former
    )
