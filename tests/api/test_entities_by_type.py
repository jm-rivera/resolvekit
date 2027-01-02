"""``entities()`` lists the entities of a type."""

import json
import shutil
import sqlite3
from contextlib import closing
from datetime import date

import pytest

import resolvekit as rk
from resolvekit import ResolvekitWarning, Resolver, ResolverSpec
from resolvekit._core.datapack import LoadedDataPack
from resolvekit.errors import UnknownOutputError
from resolvekit.specs import Column, Modules, RecordSource


@pytest.fixture(scope="module")
def bundled():
    with Resolver.auto(warm=False) as resolver:
        yield resolver


def test_countries_are_those_of_the_day(bundled):
    today = bundled.entities("geo.country")
    ids = [record.entity_id for record in today]
    assert ids == sorted(set(ids))
    assert {record.entity_type for record in today} == {"geo.country"}
    assert {"country/KEN", "country/SSD"} <= set(ids)
    assert "country/CSK" not in ids

    before = bundled.entities("geo.country", as_of="1980-01-01", to="dcid")
    assert "country/CSK" in before
    assert "country/SSD" not in before
    assert before == bundled.entities("geo.country", as_of=date(1980, 1, 1), to="dcid")


def test_values_are_in_the_order_of_the_records(bundled):
    kinds = ["org.institution", "geo.continental_union"]
    records = bundled.entities(kinds)
    assert {record.entity_type for record in records} == set(kinds)
    assert bundled.entities(kinds, to="name") == [r.canonical_name for r in records]
    assert None in bundled.entities("geo.country", to="iso2")
    with pytest.raises(UnknownOutputError):
        bundled.entities(kinds, to="aliases")


def test_a_domain_stands_for_its_types(bundled):
    found = {record.entity_id for record in bundled.entities("org")}
    assert {"groups/NATO", "org/oecd:provider:963"} <= found
    assert "country/KEN" not in found


def test_unknown_types_warn_and_own_types_are_found():
    rows = [{"id": "b", "name": "Birch"}, {"id": "a", "name": "Aster"}]
    with Resolver.from_records(rows, name="name", id="id", warm=False) as resolver:
        assert resolver.entities("custom", to="name") == ["Aster", "Birch"]
        with pytest.warns(ResolvekitWarning):
            assert resolver.entities("geo.country") == []
        with pytest.raises(ValueError, match="entity_type"):
            resolver.entities([])


def test_an_id_of_two_domains_has_one_record():
    rows = [{"id": "KEN", "name": "Kenya project"}, {"id": "CSK", "name": "Brno"}]
    rows += [{"id": "DDR", "name": "Jena", "kind": "geo.country"}]
    spec = ResolverSpec(
        sources=[
            Modules(),
            RecordSource(
                "rows",
                name="name",
                id="id",
                domain="projects",
                namespace="country",
                entity_type=Column("kind"),
            ),
        ]
    )
    with Resolver.from_spec(spec, inputs={"rows": rows}) as resolver:
        for to in (None, "name"):
            listed = resolver.entities("projects", to=to)
            names = listed if to else [record.canonical_name for record in listed]
            assert names == ["Brno", "Kenya project"]
        both = {r.entity_id: r for r in resolver.entities(["geo", "projects"])}
        assert both["country/KEN"].entity_type == "geo.country"
        assert "Jena" in resolver.entities("geo.country", to="name")
        # The country ended in 1992, and the project has no end.
        assert both["country/CSK"].canonical_name == "Brno"


def test_a_place_with_a_second_type_is_listed_for_both(
    geo_test_datapack, tmp_path, monkeypatch
):
    # Only resolvekit's own modules can give one place two types.
    monkeypatch.setattr(LoadedDataPack, "is_shipped", property(lambda pack: True))
    packs = []
    for kind in ("geo.admin1", "geo.city"):
        pack = shutil.copytree(geo_test_datapack, tmp_path / kind)
        file = pack / "metadata.json"
        metadata = json.loads(file.read_text()) | {"module_id": kind}
        file.write_text(json.dumps(metadata))
        with closing(sqlite3.connect(pack / "entities.sqlite")) as conn, conn:
            conn.execute("UPDATE entities SET entity_type = ?", (kind,))
        packs.append(pack)
    with Resolver.from_datapacks(datapack_paths=packs, warm=False) as resolver:
        admin = resolver.entities("geo.admin1")
        assert [record.entity_id for record in admin] == ["country/GBR", "country/USA"]
        assert resolver.entities("geo.city") == admin


def test_a_resolver_over_a_runner_lists_an_exact_type(bundled):
    assert bundled.entities("geo.country", to="dcid") == Resolver(
        runner=bundled._runner
    ).entities("geo.country", to="dcid")


def test_the_module_function_reads_the_active_resolver():
    with (
        Resolver.from_records(
            [{"id": "a", "name": "Aster"}], name="name", id="id"
        ) as own,
        rk.override(own),
    ):
        assert rk.entities("custom", to="name") == ["Aster"]
