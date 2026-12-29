"""Public records must not expose mutable containers owned by the SQLite LRU."""

import pytest

from resolvekit import EntityRecord, Resolver


@pytest.mark.parametrize("route", ["attached", "pivot", "id", "code", "batch", "store"])
def test_mutating_one_record_cannot_change_a_later_projection(route: str) -> None:
    with Resolver.from_modules(module_ids=["geo.countries"]) as r:
        expected = r.entity("country/FRA")
        assert expected and expected.iso3 == "FRA"
        if route == "attached":
            record = r.resolve("France", to=None, include_entity=True).entity
        elif route == "pivot":
            record = r.resolve("France", to=EntityRecord)
        elif route == "id":
            record = r.entity("country/FRA")
        elif route == "code":
            record = r.entity(iso2="FR")
        elif route == "batch":
            record = (
                r.bulk(values=["France"], to="iso3", output="record").source[0].entity
            )
        else:
            record = r.store_for_domain("geo").get_entity("country/FRA")

        assert isinstance(record, EntityRecord)
        record.names.clear()
        record.codes.clear()
        record.relations.clear()
        record.attributes["test"] = True

        assert r.resolve("France", to="iso3") == "FRA"
        assert r.entity("country/FRA") == expected
        assert expected.iso3 == "FRA"
        assert "test" not in expected.attributes
