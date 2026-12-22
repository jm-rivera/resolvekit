"""Named record recipe rebuilds, ordered overlays, and legacy column diagnostics."""

import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from resolvekit import Resolver, ResolverSpec
from resolvekit.capabilities import ExactMatching
from resolvekit.core.datapack import DataPackMetadata
from resolvekit.specs import Column, EntityType, Overlay, RecordSource


def _company_source(**kwargs) -> RecordSource:
    return RecordSource(
        "companies", id="key", name="name", namespace="company", cache=False, **kwargs
    )


def test_rebuild_uses_ordered_overlays_and_bound_data() -> None:
    companies = [{"key": "0017", "name": "Lunar Supply", "reg": "R17"}]
    updates = [{"reg": "R17", "nickname": "Bluebird"}]
    additions = [{"name": "Bluebird", "nickname": "Moonlight"}]
    declarations = [
        Overlay("updates", link_on=["reg"], add_aliases=["nickname"], cache=False),
        Overlay("additions", link_on=["name"], add_aliases=["nickname"], cache=False),
    ]
    spec = ResolverSpec(
        records=_company_source(codes=["reg"]), overlays=declarations, warm=False
    )
    declarations.reverse()
    spec = ResolverSpec.model_validate_json(spec.model_dump_json())

    class Subclass(Resolver):
        pass

    with Subclass.from_spec(
        spec,
        inputs={"companies": companies, "updates": updates, "additions": additions},
    ) as resolver:
        assert isinstance(resolver, Subclass)
        assert resolver.resolve_id("Bluebird") == "company/0017"
        assert resolver.resolve_id("Moonlight") == "company/0017"
        assert resolver.resolve("Moonlight", to="reg") == "R17"

    companies[0]["key"] = "0028"
    with Resolver.from_spec(
        spec,
        inputs={"companies": companies, "updates": updates, "additions": additions},
    ) as rebuilt:
        assert rebuilt.resolve_id("Moonlight") == "company/0028"


def test_invalid_bindings_precede_any_base_open_or_rows() -> None:
    spec = ResolverSpec(
        records=_company_source(), overlays=[Overlay("other", link_on=["name"])]
    )

    class Unreadable:
        def iter_rows(self, *, named: bool):
            raise AssertionError("read rows from an invalid binding")

    with (
        patch.object(Resolver, "from_records") as open_records,
        pytest.raises(ValueError, match=r"missing \['other'\].*extra \['typo'\]"),
    ):
        Resolver.from_spec(
            spec, inputs={"companies": Unreadable(), "typo": Unreadable()}
        )
    open_records.assert_not_called()


def test_duplicate_declarations_and_empty_names_are_rejected() -> None:
    with pytest.raises(ValidationError, match="input names must be distinct"):
        ResolverSpec(
            records=_company_source(),
            overlays=[Overlay("companies", link_on=["name"])],
        )
    with pytest.raises(ValidationError, match="input"):
        Overlay(" ", link_on=["name"])
    with pytest.raises(ValidationError, match="one selected domain"):
        ResolverSpec(
            source="auto",
            domains=["geo", "org"],
            overlays=[Overlay("companies", link_on=["name"])],
        )


def test_runtime_multi_domain_rejects_before_reading_rows(
    geo_test_datapack: Path,
) -> None:
    spec = ResolverSpec(
        source="auto", overlays=[Overlay("companies", link_on=["name"])]
    )

    class Unreadable:
        def iter_rows(self, *, named: bool):
            raise AssertionError("read named overlay data before selecting a domain")

    with Resolver.from_records(
        [{"name": "Lunar Supply"}], name="name", cache=False, warm=False
    ) as custom:
        pack = custom._selection.bases[0]
        with (
            patch(
                "resolvekit.core.api.loading.module_catalog.list_available_modules",
                return_value={
                    "geo.countries": geo_test_datapack,
                    pack.module_id: pack.load_path,
                },
            ),
            patch(
                "resolvekit.core.api.loading.pack_loader._create_pack_instances"
            ) as build,
            pytest.raises(ValueError, match=r"single selected domain.*'geo', 'custom'"),
        ):
            Resolver.from_spec(spec, inputs={"companies": Unreadable()})
        build.assert_not_called()


@pytest.mark.parametrize(
    ("backend", "key", "configured_key", "alias_column", "error"),
    [
        ("pandas", "0017", "skuu", "alias", "missing column 'skuu'"),
        ("polars", "0017", "skuu", "alias", "missing column 'skuu'"),
        ("pandas", None, "sku", "alias", "ID column 'sku' is null or blank in row 1"),
        ("polars", None, "sku", "alias", "ID column 'sku' is null or blank in row 1"),
        ("pandas", "0017", "sku", "aliass", "missing column 'aliass'"),
        ("polars", "0017", "sku", "aliass", "missing column 'aliass'"),
    ],
)
def test_strict_frame_inputs_and_legacy_results(
    backend: str, key: str | None, configured_key: str, alias_column: str, error: str
) -> None:
    frame_type = pytest.importorskip(backend).DataFrame
    frame = frame_type([{"name": "Lunar Supply", "sku": key, "alias": "Bluebird"}])
    spec = ResolverSpec(
        records=RecordSource(
            "companies",
            name="name",
            id=configured_key,
            aliases=alias_column,
            namespace="company",
            cache=False,
        ),
        warm=False,
    )
    with pytest.raises(ValueError, match=f"Input 'companies'.*{error}"):
        Resolver.from_spec(spec, inputs={"companies": frame})

    with pytest.warns(DeprecationWarning, match=f"({configured_key}|{alias_column})"):
        resolver = Resolver.from_records(
            frame,
            name="name",
            id=configured_key,
            aliases=alias_column,
            namespace="company",
            cache=False,
            warm=False,
        )
    with resolver:
        expected = (
            "company/0" if key is None or configured_key != "sku" else "company/0017"
        )
        assert resolver.resolve_id("Lunar Supply") == expected


def test_names_and_declared_ids_are_checked_in_each_row() -> None:
    spec = ResolverSpec(records=_company_source(), warm=False)
    rows = [{"key": "0017", "name": "Lunar Supply"}, {"name": "Umbra Furnishings"}]
    with pytest.raises(ValueError, match="ID column 'key' is missing in row 2"):
        Resolver.from_spec(spec, inputs={"companies": rows})
    rows[1] = {"key": "0018", "name": "  "}
    with pytest.raises(ValueError, match="row 2 has no name in columns"):
        Resolver.from_spec(spec, inputs={"companies": rows})


def test_lazy_frame_requires_explicit_collection() -> None:
    polars = pytest.importorskip("polars")
    spec = ResolverSpec(records=_company_source(), warm=False)
    data = polars.LazyFrame({"key": ["0017"], "name": ["Lunar Supply"]})
    with pytest.raises(ValueError, match=r"Input 'companies'.*call collect\(\)"):
        Resolver.from_spec(spec, inputs={"companies": data})


@pytest.mark.parametrize("kind", [Column("category"), EntityType("category")])
def test_entity_type_column_and_literal_are_distinct(kind: Column | EntityType) -> None:
    spec = ResolverSpec(records=_company_source(entity_type=kind), warm=False)
    spec = ResolverSpec.model_validate_json(spec.model_dump_json(exclude_defaults=True))
    rows = [{"key": "0017", "name": "Lunar Supply", "category": "manufacturer"}]
    expected = "manufacturer" if isinstance(kind, Column) else "category"
    with Resolver.from_spec(spec, inputs={"companies": rows}) as resolver:
        entity = resolver.store_for_domain("custom").get_entity("company/0017")
        assert entity is not None
        assert entity.entity_type == expected


def test_named_file_input_and_automatic_id(tmp_path: Path) -> None:
    csv = tmp_path / "companies.csv"
    csv.write_text("name\nLunar Supply\n", encoding="utf-8")
    spec = ResolverSpec(
        records=RecordSource("companies", name=["name"], cache=False), warm=False
    )
    with Resolver.from_spec(spec, inputs={"companies": csv}) as resolver:
        assert resolver.resolve_id("Lunar Supply") == "custom/0"


def test_unknown_pack_rejected_before_reading_input():
    spec = ResolverSpec(records=_company_source(domain="unregistered"))
    with (
        patch("resolvekit.core.api._spec_inputs.read_records") as read,
        pytest.raises(ValueError, match="unregistered"),
    ):
        Resolver.from_spec(spec, inputs={"companies": []})
    read.assert_not_called()


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("rows.csv", "key,key,name\noriginal,replaced,Bluebird\n"),
        ("rows.json", '[{"key":"original","key":"replaced","name":"Bluebird"}]'),
        ("rows.jsonl", '{"key":"original","key":"replaced","name":"Bluebird"}\n'),
    ],
)
def test_named_file_rejects_duplicate_fields(tmp_path, filename, content):
    path = tmp_path / filename
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        Resolver.from_spec(
            ResolverSpec(records=_company_source()), inputs={"companies": path}
        )


def _inventory_spec(**options):
    return ResolverSpec(
        records=_company_source(codes=["reg"]),
        overlays=[
            Overlay("inventory", link_on=["reg"], add_codes=["sku"], cache=False),
            Overlay("titles", link_on=["sku"], add_aliases="alias", cache=False),
        ],
        **options,
    )


_INVENTORY = {
    "companies": [{"key": "0017", "name": "Lunar Supply", "reg": "R17"}],
    "inventory": [{"reg": "R17", "sku": "S17"}],
    "titles": [{"sku": "S17", "alias": "Moonlight"}],
}


def test_named_overlays_open_one_runtime_on_the_final_catalogue():
    from resolvekit.capabilities import ExactMatching

    spec = ResolverSpec.model_validate_json(
        _inventory_spec(default_to="sku").model_dump_json()
    )
    with (
        patch.object(Resolver, "_start_background_warmup") as warm,
        Resolver.from_spec(spec, inputs=_INVENTORY) as resolver,
    ):
        warm.assert_called_once_with()
        assert resolver.resolve("Moonlight") == "S17"
        assert resolver.profile.for_domain("custom").code_systems == {"reg", "sku"}
        paths = [pack.load_path for pack in resolver._selection.packs]
        assert len(paths) == 3
        child = resolver.variant(capabilities=[ExactMatching()])
    with child:
        assert child.resolve("Moonlight") == "S17"
        assert all(path.exists() for path in paths)
    assert all(not path.exists() for path in paths)


@pytest.mark.parametrize(
    ("fail_at", "error", "match"),
    [
        ("link", ValueError, "unknown system"),
        ("output", ValueError, "unknown output token"),
        ("warm", RuntimeError, "warm"),
    ],
)
def test_failed_named_open_cleans_private_builds(
    tmp_path, monkeypatch, fail_at, error, match
):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    inputs = dict(_INVENTORY)
    if fail_at == "link":
        inputs["inventory"] = [{"reg": "unknown", "sku": "S17"}]
    spec = _inventory_spec(default_to="bad_output" if fail_at == "output" else "sku")
    with (
        patch.object(
            Resolver, "_start_background_warmup", side_effect=RuntimeError("warm")
        ) as warm,
        pytest.raises(error, match=match),
    ):
        Resolver.from_spec(spec, inputs=inputs)
    assert warm.call_count == (1 if fail_at == "warm" else 0)
    assert not list(tmp_path.glob("resolvekit-byod-*"))


@pytest.mark.parametrize("source", ["auto", "lite", "modules", "datapacks"])
def test_named_overlay_on_existing_datapack(geo_test_datapack: Path, source: str):
    class LocalResolver(Resolver):
        _LITE_GEO_MODULE_IDS = ("geo.countries",)

    selection = {
        "auto": {"domains": ["geo"]},
        "lite": {},
        "modules": {"module_ids": ["geo.countries"]},
        "datapacks": {"datapack_paths": [geo_test_datapack]},
    }[source]
    spec = ResolverSpec.model_validate(
        {
            "source": source,
            **selection,
            "overlays": [
                Overlay("codes", link_on=["iso3"], add_codes=["internal"], cache=False)
            ],
            "default_to": "internal",
            "warm": False,
        }
    )
    with (
        patch(
            "resolvekit.core.api.loading.module_catalog.list_available_modules",
            return_value={"geo.countries": geo_test_datapack},
        ),
        LocalResolver.from_spec(
            spec, inputs={"codes": [{"iso3": "GBR", "internal": "Group7"}]}
        ) as resolver,
    ):
        assert isinstance(resolver, LocalResolver)
        assert resolver.resolve("United Kingdom") == "Group7"


def test_named_overlay_ignores_layers_of_unregistered_domains(tmp_path):
    with Resolver.from_records(
        [{"name": "Aster Marine"}], name="name", cache=False, warm=False
    ) as base:
        path = base._selection.bases[0].load_path
        metadata = DataPackMetadata.from_file(path / "metadata.json")
        unused_base = tmp_path / "unused-base"
        unused_overlay = tmp_path / "unused-overlay"
        shutil.copytree(path, unused_base)
        shutil.copytree(path, unused_overlay)
        metadata.model_copy(
            update={
                "datapack_id": unused_base.name,
                "module_id": unused_base.name,
                "domain_pack_id": "unregistered",
            }
        ).to_file(unused_base / "metadata.json")
        metadata.model_copy(
            update={
                "datapack_id": unused_overlay.name,
                "module_id": unused_overlay.name,
                "domain_pack_id": "unregistered",
                "pack_type": "overlay",
                "base_module_ids": [unused_base.name],
                "link_keys": ["name"],
            }
        ).to_file(unused_overlay / "metadata.json")

        spec = ResolverSpec(
            source="datapacks",
            datapack_paths=[path, unused_base, unused_overlay],
            overlays=[
                Overlay("updates", link_on=["name"], add_aliases="alias", cache=False)
            ],
            warm=False,
        )
        with Resolver.from_spec(
            spec, inputs={"updates": [{"name": "Aster Marine", "alias": "Trawler"}]}
        ) as resolver:
            assert resolver.resolve_id("Trawler") == "custom/0"
            with resolver.variant(capabilities=[ExactMatching()]) as variant:
                assert variant.resolve_id("Trawler") == "custom/0"
            with resolver.snapshot() as snapshot, snapshot.open() as reopened:
                assert reopened.resolve_id("Trawler") == "custom/0"


def test_named_overlay_rejects_artifacts_changed_during_intake(tmp_path):
    with Resolver.from_records(
        [{"name": "Sunbird"}], name="name", cache=False, warm=False
    ) as base:
        pack = tmp_path / "source"
        shutil.copytree(base._selection.bases[0].load_path, pack)
    metadata = pack / "metadata.json"
    aux = pack / "aux.txt"
    aux.write_text("original")
    DataPackMetadata.from_file(metadata).model_copy(
        update={"artifacts": {"aux": "aux.txt"}}
    ).to_file(metadata)

    class Input:
        def iter_rows(self, *, named):
            aux.write_text("replaced during intake")
            yield {"name": "Sunbird", "alias": "Trawler"}

    spec = ResolverSpec(
        datapack_paths=[pack],
        overlays=[
            Overlay("updates", link_on=["name"], add_aliases="alias", cache=False)
        ],
        warm=False,
    )
    with pytest.raises(ValueError, match="artifact changed"):
        Resolver.from_spec(spec, inputs={"updates": Input()})


def test_named_overlay_respects_subclass_input_transformation():
    class LocalResolver(Resolver):
        @classmethod
        def from_records(cls, data, **options):
            return super().from_records(
                [*data, {"key": "extra", "name": "Additional Company"}], **options
            )

    spec = ResolverSpec(
        records=_company_source(),
        warm=False,
        overlays=[
            Overlay("updates", link_on=["name"], add_aliases="alias", cache=False)
        ],
    )
    inputs = {
        "companies": [{"key": "base", "name": "Base Company"}],
        "updates": [{"name": "Additional Company", "alias": "Bluebird"}],
    }
    with LocalResolver.from_spec(spec, inputs=inputs) as resolver:
        assert resolver.resolve_id("Bluebird") == "company/extra"


def test_empty_overlay_rows_have_no_columns_to_check():
    spec = ResolverSpec(
        records=RecordSource("base", name="name", codes=["sku"]),
        overlays=[Overlay("updates", link_on=["sku"], add_aliases="nick")],
    )
    rows = [{"name": "Copper Finch", "sku": "C17"}]
    with Resolver.from_spec(spec, inputs={"base": rows, "updates": []}) as resolver:
        assert resolver.resolve_id("Copper Finch") == "custom/0"


def test_from_records_rejects_a_missing_entity_type_column():
    with pytest.raises(ValueError, match="'knd' is missing"):
        Resolver.from_records(
            [{"name": "Acme", "kind": "firm"}],
            name="name",
            entity_type=Column("knd"),
            cache=False,
        )
