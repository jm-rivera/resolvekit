"""Public behavior and work bounds for cached projections."""

from unittest.mock import patch

import pytest

from resolvekit import EntityRecord, Resolver


def test_repeated_scalar_and_batch_exports_share_decisions():
    with Resolver.from_modules(module_ids=["geo.countries"]) as r:
        store = r._runner.store_for_domain("geo")
        with patch.object(r._runner, "resolve", wraps=r._runner.resolve) as decide:
            assert r.resolve("France", to=None).entity is None
            assert r.resolve("France", to="iso3") == "FRA"
            assert r.to("iso2").resolve("France") == "FR"
            assert r.resolve("France", to=EntityRecord).iso3 == "FRA"
            assert r.resolve("France", include_entity=True).entity.iso3 == "FRA"
            assert r.to("iso3").resolve("France") == "FRA"
            assert r.to("iso3").bulk(values=["France"] * 8) == ["FRA"] * 8
            rows = r.bulk(values=["France"] * 8, to=EntityRecord)
            assert rows[0].iso3 == "FRA"
            assert decide.call_count == 1
            rows[0].codes.clear()
            assert r.resolve("France", to="iso3") == "FRA"
            assert r.resolve("France", to=None).entity is None
            with patch.object(store, "get_entity", wraps=store.get_entity) as read:
                assert r.bulk(values=["France"] * 8, to=None).source[0].entity is None
                read.assert_not_called()


def test_explicit_and_implicit_decisions_never_share_entries():
    with Resolver.from_modules(module_ids=["geo.countries"]) as r:
        store = r._runner.store_for_domain("geo")
        assert r.resolve("NA").entity_id is None
        with patch.object(store, "lookup_code", wraps=store.lookup_code) as lookup:
            assert r.resolve("NA", from_system="iso2").entity_id == "country/NAM"
            count = lookup.call_count
            assert count > 0
            assert r.bulk(values=["NA"], from_system="iso2", to="iso3") == ["NAM"]
            assert lookup.call_count == count
        assert r.resolve("NA", to="iso3") is None
        assert r.resolve("NA", from_system="iso3").entity_id is None


def test_export_reads_one_record_for_cached_aliases():
    with Resolver.from_modules(module_ids=["geo.countries"]) as r:
        names = ["France", "French Republic"]
        assert [r.resolve_id(s) for s in names] == ["country/FRA"] * 2
        store = r._runner.store_for_domain("geo")
        with patch.object(store, "get_entity", wraps=store.get_entity) as read:
            assert r.bulk(values=names * 8, to="iso3") == ["FRA"] * 16
            assert read.call_count == 1
            result = r.bulk(values=names * 8)
            assert result.to(["iso3", "name"]) == ["FRA"] * 16
            assert read.call_count == 2


@pytest.mark.parametrize("cache_size", [0, 16])
def test_deadlines_still_run_on_warmed_results(cache_size):
    with Resolver.from_modules(
        module_ids=["geo.countries"], cache_size=cache_size
    ) as r:
        assert r.resolve("France", to="iso3") == "FRA"
        assert r.resolve("France", timeout=1e-12).status.value == "error"
        assert r.resolve("France", to="iso3") == "FRA"
        if cache_size:
            assert r.info.cache.hits == 1
        else:
            assert r.info.cache is None


def test_alias_rows_have_independent_record_containers():
    with Resolver.from_modules(module_ids=["geo.countries"]) as r:
        values = ["France", "French Republic"]
        for first, second in (
            r.bulk(values=values, to=EntityRecord),
            r.bulk(values=values).to(EntityRecord),
        ):
            first.codes.clear()
            assert second.iso3 == "FRA"


def test_explicit_hydration_respects_store_timeout():
    with Resolver.from_modules(module_ids=["geo.countries"]) as r:
        r.resolve("FR", from_system="iso2")
        store = r._runner.store_for_domain("geo")
        with patch.object(store, "get_entity", side_effect=TimeoutError):
            result = r.resolve("FR", from_system="iso2", include_entity=True)
            assert result.status.value == "error"
            assert result.explain().primary_source == "timeout"
        assert r.resolve("FR", from_system="iso2", to="iso3") == "FRA"


def test_pack_qualified_exports_for_shared_ids(tmp_path):
    import json
    from shutil import copytree

    paths = []
    for domain, kind, name, sku in [
        ("geo", "geo.country", "Copperland", "GL"),
        ("org", "org.company", "Magpie Association", "OL"),
    ]:
        with Resolver.from_records(
            [{"name": name, "sku": sku}],
            domain=domain,
            entity_type=kind,
            name="name",
            namespace="same",
            codes=["sku"],
            cache=False,
            warm=False,
        ) as base:
            path = copytree(
                base._loaded_modules[domain][0].base_path, tmp_path / domain
            )
        # Separate modules may use the same local ID namespace.
        metadata = path / "metadata.json"
        data = json.loads(metadata.read_text(encoding="utf-8"))
        data.update(datapack_id=f"{domain}-shared-id", module_id=f"{domain}.shared")
        metadata.write_text(json.dumps(data), encoding="utf-8")
        paths.append(path)
    with Resolver.from_datapacks(datapack_paths=paths, warm=False) as r:
        names = ["Copperland", "Magpie Association"]
        assert [r.resolve(n, to="sku") for n in names] == ["GL", "OL"]
        assert r.bulk(values=names, to="sku") == ["GL", "OL"]
        spans = r.parse(" and ".join(names), to="sku").entities
        assert [(s.entity_id, s.pack_id, s.output) for s in spans] == [
            ("same/0", "geo", "GL"),
            ("same/0", "org", "OL"),
        ]


@pytest.mark.parametrize("first", [None, "org"])
def test_unscoped_and_scoped_calls_keep_distinct_exact_decisions(first):
    with Resolver.from_modules(
        module_ids=["geo.countries", "org.institutions"], warm=False
    ) as r:
        for scope in (first, None, "org", None):
            expected = "country/DEU" if scope is None else None
            assert r.resolve_id("DEU", from_system="iso3", domain=scope) == expected
            assert (
                r.bulk(values=["DEU"], from_system="iso3", domain=scope)
                .source[0]
                .entity_id
                == expected
            )
