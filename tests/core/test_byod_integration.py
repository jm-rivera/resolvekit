"""End-to-end integration tests for Resolver.from_records and Resolver.augment.

Verifies: augment adds an alias that resolves through a new resolver;
from_records stands up a custom pack that resolves names and codes.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from resolvekit._core import registry
from resolvekit._core.api.resolver import Resolver
from resolvekit._core.byod.build import build_byod_pack
from resolvekit._core.byod.intake import RecordSchema
from resolvekit._core.byod.result import AugmentResult
from resolvekit._core.datapack import NORMALIZER_VERSION
from resolvekit._core.errors import UnknownCodeSystemError
from resolvekit._core.model import MatchTier, ResolutionStatus
from resolvekit._core.util.normalization import TextNormalizer
from resolvekit._packs.org.build.builder import OrgDataPackBuilder
from resolvekit._packs.org.pack import ORG_NORMALIZATION_PROFILE, OrgPack
from resolvekit._shared import BaseDataPackBuilder


def _write_geo_base(path: Path, *, include_ecuador: bool = False) -> Path:
    """Build a minimal geo base pack under *path* and return the pack dir.

    Creates entity ``geo/FRA`` with canonical name "France" and code
    ``iso3="FRA"``.  The pack is written using the low-level builder to keep
    the fixture independent of the BYOD verbs under test.
    """
    pack_dir = path / "geo.base"
    pack_dir.mkdir(parents=True, exist_ok=True)

    builder = BaseDataPackBuilder(output_dir=pack_dir)
    builder.create_database()
    builder.add_entity(
        entity_id="geo/FRA",
        entity_type="geo.country",
        canonical_name="France",
        canonical_name_norm="france",
        attrs={},
    )
    builder.add_code("geo/FRA", "iso3", "FRA", "fra")
    builder.add_name("geo/FRA", "canonical", "France", "france", lang="en")
    if include_ecuador:
        builder.add_entity("geo/ECU", "geo.country", "Ecuador", "ecuador")
        builder.add_code("geo/ECU", "iso2", "EC", "ec")
    builder.finalize()
    builder.close()

    metadata = {
        "datapack_id": "geo.base-byod-fixture-v1",
        "module_id": "geo.base",
        "domain_pack_id": "geo",
        "module_dependencies": [],
        "entity_schema_version": "1.0.0",
        "feature_schema_version": "geo.features.v1",
        "normalizer_version": NORMALIZER_VERSION,
        "build_timestamp": "2024-01-15T10:00:00Z",
        "pack_type": "base",
        "store_type": "sqlite",
        "store_file": "entities.sqlite",
    }
    (pack_dir / "metadata.json").write_text(
        json.dumps(metadata, indent=2, ensure_ascii=True) + "\n"
    )
    return pack_dir


class TestAugmentAddsAlias:
    def test_alias_resolves_by_name(self, tmp_path: Path) -> None:
        pack_dir = _write_geo_base(tmp_path)
        r0 = Resolver.from_datapacks(datapack_paths=[pack_dir])

        r1 = r0.augment(
            [{"iso3": "FRA", "local": "République"}],
            link_on=["iso3"],
            add_aliases=["local"],
        )

        result = r1.resolve("République")
        assert result.entity_id == "geo/FRA", (
            f"expected geo/FRA, got {result.entity_id!r} (status={result.status})"
        )

    def test_original_name_still_resolves(self, tmp_path: Path) -> None:
        pack_dir = _write_geo_base(tmp_path)
        r0 = Resolver.from_datapacks(datapack_paths=[pack_dir])
        r1 = r0.augment(
            [{"iso3": "FRA", "local": "République"}],
            link_on=["iso3"],
            add_aliases=["local"],
        )
        result = r1.resolve("France")
        assert result.entity_id == "geo/FRA"


class TestAugmentAddCodes:
    def test_added_code_queryable_via_entity(self, tmp_path: Path) -> None:
        """After augment with add_codes, entity(from_system="internal_id") works."""
        pack_dir = _write_geo_base(tmp_path)
        r0 = Resolver.from_datapacks(datapack_paths=[pack_dir])

        r1 = r0.augment(
            [{"iso3": "FRA", "internal_id": "x42"}],
            link_on=["iso3"],
            add_codes=["internal_id"],
        )

        rec = r1.entity("x42", from_system="internal_id")
        assert rec is not None, "entity() returned None for added code"
        assert rec.entity_id == "geo/FRA", f"expected geo/FRA, got {rec.entity_id!r}"


class TestFromRecordsStandalone:
    def test_resolve_by_name(self, tmp_path: Path) -> None:
        r = Resolver.from_records(
            [{"id": "w1", "label": "Widget", "sku": "ABC"}],
            domain="custom",
            name="label",
            id="id",
            codes=["sku"],
        )
        result = r.resolve("Widget")
        assert result.entity_id == "custom/w1", (
            f"expected custom/w1, got {result.entity_id!r} (status={result.status})"
        )

    def test_resolve_by_code(self, tmp_path: Path) -> None:
        """from_records with domain='custom' supports entity() by code.

        entity() casefolds the lookup value, so the code value must survive
        casefolding unchanged (i.e., use lowercase codes for custom packs).
        """
        r = Resolver.from_records(
            [{"id": "w1", "label": "Widget", "sku": "abc"}],
            domain="custom",
            name="label",
            id="id",
            codes=["sku"],
        )
        rec = r.entity("abc", from_system="sku")
        assert rec is not None, "entity() returned None for code lookup"
        assert rec.entity_id == "custom/w1", (
            f"expected custom/w1, got {rec.entity_id!r}"
        )

    def test_auto_seq_id(self) -> None:
        """When id= is omitted, entity IDs are sequential integers under namespace."""
        r = Resolver.from_records(
            [{"label": "Alpha"}, {"label": "Beta"}],
            domain="custom",
            name="label",
        )
        assert r.resolve("Alpha").entity_id == "custom/0"
        assert r.resolve("Beta").entity_id == "custom/1"


class TestMintOnMiss:
    def test_mint_on_miss_resolves_by_name(self, tmp_path: Path) -> None:
        pack_dir = _write_geo_base(tmp_path)
        r0 = Resolver.from_datapacks(datapack_paths=[pack_dir])

        # "ZZZ" is not in the base, so it is minted.
        r1 = r0.augment(
            [{"iso3": "ZZZ", "local": "Zedonia"}],
            link_on=["iso3"],
            add_aliases=["local"],
            on_miss="mint",
            namespace="extra",
        )

        result = r1.resolve("Zedonia")
        assert result.is_resolved, (
            f"expected minted entity to resolve, got status={result.status}"
        )
        assert result.entity_id is not None
        assert result.entity_id.startswith("extra/"), (
            f"minted entity_id should start with 'extra/', got {result.entity_id!r}"
        )


class TestReturnReport:
    def test_happy_path_returns_resolver(self, tmp_path: Path) -> None:
        """augment without return_report returns a bare Resolver."""
        pack_dir = _write_geo_base(tmp_path)
        r0 = Resolver.from_datapacks(datapack_paths=[pack_dir])
        result = r0.augment(
            [{"iso3": "FRA", "local": "République"}],
            link_on=["iso3"],
            add_aliases=["local"],
        )
        assert isinstance(result, Resolver), f"expected Resolver, got {type(result)}"

    def test_return_report_true_gives_augment_result(self, tmp_path: Path) -> None:
        pack_dir = _write_geo_base(tmp_path)
        r0 = Resolver.from_datapacks(datapack_paths=[pack_dir])

        report = r0.augment(
            [{"iso3": "FRA", "local": "République"}],
            link_on=["iso3"],
            add_aliases=["local"],
            return_report=True,
        )
        assert isinstance(report, AugmentResult), (
            f"expected AugmentResult, got {type(report)}"
        )
        assert isinstance(report.resolver, Resolver)
        assert report.linked == 1
        assert report.minted == 0
        assert report.skipped == 0
        assert report.ambiguous == 0

    def test_return_report_with_skip(self, tmp_path: Path) -> None:
        pack_dir = _write_geo_base(tmp_path)
        r0 = Resolver.from_datapacks(datapack_paths=[pack_dir])

        report = r0.augment(
            [
                {"iso3": "FRA", "local": "République"},
                {"iso3": "ZZZ", "local": "Zedonia"},  # no match, skipped
            ],
            link_on=["iso3"],
            add_aliases=["local"],
            on_miss="skip",
            return_report=True,
        )
        assert isinstance(report, AugmentResult)
        assert report.linked == 1
        assert report.skipped == 1
        assert [error.partition(":")[0] for error in report.errors] == [
            "record 1 (iso3='ZZZ')"
        ]


class TestErrorCases:
    def test_empty_link_on_raises(self, tmp_path: Path) -> None:
        pack_dir = _write_geo_base(tmp_path)
        r = Resolver.from_datapacks(datapack_paths=[pack_dir])

        with pytest.raises(ValueError, match="link_on cannot be empty"):
            r.augment(
                [{"iso3": "FRA"}],
                link_on=[],
            )

    def test_unknown_link_on_system_raises(self, tmp_path: Path) -> None:
        """augment with an unknown link_on system raises ValueError listing available."""
        pack_dir = _write_geo_base(tmp_path)
        r = Resolver.from_datapacks(datapack_paths=[pack_dir])

        with pytest.raises(ValueError, match="nope"):
            r.augment(
                [{"nope": "X"}],
                link_on=["nope"],
            )

    def test_invalid_namespace_raises(self) -> None:
        """from_records with namespace='../evil' raises ValueError (path-traversal guard)."""
        with pytest.raises(ValueError, match=r"\.\./evil"):
            Resolver.from_records(
                [{"id": "w1", "label": "Widget"}],
                domain="custom",
                name="label",
                id="id",
                namespace="../evil",
            )

    def test_invalid_namespace_in_augment_raises(self, tmp_path: Path) -> None:
        pack_dir = _write_geo_base(tmp_path)
        r = Resolver.from_datapacks(datapack_paths=[pack_dir])

        with pytest.raises(ValueError, match=r"\.\./evil"):
            r.augment(
                [{"iso3": "ZZZ", "local": "Zedonia"}],
                link_on=["iso3"],
                on_miss="mint",
                namespace="../evil",
            )


class TestMultiRowPerEntityIntegration:
    def test_two_rows_same_base_entity_no_crash_aliases_both_resolve(
        self, tmp_path: Path
    ) -> None:
        """Both aliases of two rows for one base entity resolve."""
        pack_dir = _write_geo_base(tmp_path)
        r0 = Resolver.from_datapacks(datapack_paths=[pack_dir])

        report = r0.augment(
            [
                {"iso3": "FRA", "local": "République française"},
                {"iso3": "FRA", "local": "Frankreich"},
            ],
            link_on=["iso3"],
            add_aliases=["local"],
            return_report=True,
        )

        assert isinstance(report, AugmentResult)
        assert report.linked == 2, (
            f"expected 2 linked rows (both iso3=FRA), got {report.linked}"
        )

        r1 = report.resolver
        res1 = r1.resolve("République française")
        assert res1.entity_id == "geo/FRA", (
            f"first alias should resolve to geo/FRA, got {res1.entity_id!r}"
        )
        res2 = r1.resolve("Frankreich")
        assert res2.entity_id == "geo/FRA", (
            f"second alias should resolve to geo/FRA, got {res2.entity_id!r}"
        )


class TestAugmentColumnsRename:
    def test_renamed_name_column_links_row(self, tmp_path: Path) -> None:
        """augment(columns={"name": "country_name"}) links the row.

        The columns= parameter maps logical role names to actual data columns.
        """
        pack_dir = _write_geo_base(tmp_path)
        r0 = Resolver.from_datapacks(datapack_paths=[pack_dir])

        report = r0.augment(
            [{"country_name": "France", "iso3": "FRA"}],
            link_on=["iso3"],
            columns={"name": "country_name"},
            return_report=True,
        )

        assert isinstance(report, AugmentResult)
        assert report.linked == 1, (
            f"expected 1 linked row after columns= rename, got {report.linked}"
        )

    @pytest.mark.parametrize(
        "options",
        [
            {"columns": {"id": "gone"}},
            {"add_aliases": "gone"},
            {"add_aliases": ["short"], "columns": {"short": "gone"}},
            {"add_attrs": ["gone"]},
        ],
    )
    def test_missing_column_raises(self, tmp_path: Path, options) -> None:
        pack_dir = _write_geo_base(tmp_path)
        with Resolver.from_datapacks(datapack_paths=[pack_dir]) as base:
            with pytest.raises(ValueError, match="'gone' not found"):
                base.augment(
                    [{"name": "France", "iso3": "FRA"}], link_on=["iso3"], **options
                )
            # An empty table has no columns to compare with.
            base.augment([], link_on=["iso3"], **options).close()

    @pytest.mark.parametrize(
        "options", [{"id": "gone"}, {"aliases": "gone"}, {"aliases": ["name", "gone"]}]
    )
    def test_missing_column_raises_without_a_base(self, options) -> None:
        with pytest.raises(ValueError, match="'gone' not found"):
            Resolver.from_records([{"name": "France"}], name="name", **options)
        Resolver.from_records([], name="name", warm=False, **options).close()


class TestFromRecordsGeoDomain:
    def test_resolve_by_name(self) -> None:
        r = Resolver.from_records(
            [{"name": "France", "iso3": "FRA"}],
            domain="geo",
            name="name",
            codes=["iso3"],
        )
        result = r.resolve("France")
        assert result.entity_id is not None, (
            f"expected non-None entity_id, got status={result.status}"
        )

    def test_resolve_by_code(self) -> None:
        """entity(from_system="iso3") resolves for geo BYOD packs, case-insensitively.

        GeoNormalizer casefolds code values at build time, so iso3 is stored
        as "fra". The query side normalizes through the same GeoNormalizer,
        so both "FRA" and "fra" query forms resolve to the stored code.
        """
        r = Resolver.from_records(
            [{"name": "France", "iso3": "FRA"}],
            domain="geo",
            name="name",
            codes=["iso3"],
        )
        expected = r.resolve("France").entity_id
        assert expected is not None

        rec_upper = r.entity("FRA", from_system="iso3")
        assert rec_upper is not None, "geo entity('FRA') returned None"
        assert rec_upper.entity_id == expected

        rec_lower = r.entity("fra", from_system="iso3")
        assert rec_lower is not None, "geo entity('fra') returned None"
        assert rec_lower.entity_id == expected

        assert r.entity("ZZZ", from_system="iso3") is None
        with pytest.raises(UnknownCodeSystemError):
            r.entity("FRA", from_system="is03")


class TestFromRecordsOrgDomain:
    def test_resolve_by_name(self) -> None:
        """from_records(domain='org') mints a standalone org pack whose names resolve."""
        r = Resolver.from_records(
            [{"name": "World Health Organization", "acronym": "WHO"}],
            domain="org",
            name="name",
            codes=["acronym"],
        )
        result = r.resolve("World Health Organization")
        assert result.entity_id is not None, (
            f"expected non-None entity_id, got status={result.status}"
        )

    def test_resolve_by_code(self) -> None:
        """An org entity lookup by code ignores case."""
        r = Resolver.from_records(
            [{"name": "World Health Organization", "acronym": "who"}],
            domain="org",
            name="name",
            codes=["acronym"],
        )
        rec = r.entity("who", from_system="acronym")
        assert rec is not None, "entity() returned None for org domain"
        assert rec.entity_id is not None
        # An uppercase query form also matches the stored code.
        assert r.entity("WHO", from_system="acronym") is not None
        assert r.entity("WHO", from_system="acronym").entity_id == rec.entity_id

    @pytest.mark.parametrize("cache", [False, True])
    def test_typos_are_corrected_also_in_saved_copies(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cache: bool
    ) -> None:
        monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
        with (
            Resolver.from_records(
                [{"id": "h", "name": "Horizon Logistics"}],
                domain="org",
                namespace="suppliers",
                name="name",
                id="id",
                cache=cache,
            ) as base,
            base.augment(
                [
                    {"id": "h", "name": "Horizon Logistics", "other": "Copper Finch"},
                    {"id": "r", "name": "Riverside Freight", "other": None},
                ],
                link_on=["name"],
                columns={"id": "id"},
                add_aliases="other",
                on_miss="mint",
                namespace="suppliers",
                cache=cache,
            ) as augmented,
            # An overlay without names must not make the coverage partial.
            augmented.augment(
                [{"name": "Horizon Logistics", "town": "Voi"}],
                link_on=["name"],
                add_attrs=["town"],
                cache=cache,
            ) as described,
            described.snapshot() as snapshot,
            snapshot.open() as reopened,
        ):
            snapshot.export(tmp_path / "bundle")
            with Resolver.from_bundle(tmp_path / "bundle", strict=True) as deployed:
                assert base.resolve("Horizonn Logistics").entity_id == "suppliers/h"
                for resolver in (augmented, described, reopened, deployed):
                    for text, expected in {
                        "Horizonn Logistics": "suppliers/h",
                        "Coper Finch": "suppliers/h",
                        "Riversid Freight": "suppliers/r",
                        "Quartz Bakery": None,
                    }.items():
                        result = resolver.resolve(text)
                        assert result.entity_id == expected, text
                        assert result.is_spelling_correction == (expected is not None)
                    feature = resolver.profile.for_domain("org").fuzzy_retrieval
                    assert feature.availability == "conditional"

    def test_dictionary_does_not_change_generated_ids(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A base without a dictionary gets an overlay without one, and the same IDs."""
        monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))
        with Resolver.from_records(
            [{"id": "h", "name": "Horizon Logistics"}],
            domain="org",
            name="name",
            id="id",
        ) as base:
            path = base._loaded_modules["org"][0].load_path
        plain = shutil.copytree(path, tmp_path / "plain")
        metadata = json.loads((plain / "metadata.json").read_text())
        metadata["artifacts"] = metadata["checksums"] = None
        metadata["index_versions"]["symspell"] = None
        (plain / "metadata.json").write_text(json.dumps(metadata))

        ids = []
        for directory, corrected in ((path, True), (plain, False)):
            with (
                Resolver.from_datapacks(datapack_paths=[directory]) as base,
                base.augment(
                    [{"name": "Riverside Freight"}], link_on=["name"], on_miss="mint"
                ) as augmented,
            ):
                ids.append(augmented.resolve("Riverside Freight").entity_id)
                typo = augmented.resolve("Riversid Freight")
                assert (typo.entity_id == ids[0]) == corrected
        assert ids[0] == ids[1]

    @pytest.mark.parametrize(
        "constructor", ["inherited", "forwarded", "list", "single"]
    )
    def test_subclass_of_a_pack_corrects_added_names(
        self, monkeypatch: pytest.MonkeyPatch, constructor: str
    ) -> None:
        class Suppliers(OrgPack):
            pass

        class Forwarding(OrgPack):
            def __init__(self, **kwargs: Any) -> None:
                super().__init__(**kwargs)

        class Listing(OrgPack):
            def __init__(self, symspell_dict_paths: list[str] | None = None) -> None:
                super().__init__(symspell_dict_paths=symspell_dict_paths)

        class Single(OrgPack):
            def __init__(self, symspell_dict_path: str | None, **ignored: Any) -> None:
                super().__init__(symspell_dict_path=symspell_dict_path)

        packs = {
            "inherited": Suppliers,
            "forwarded": Forwarding,
            "list": Listing,
            "single": Single,
        }
        registry._ensure_builtin_factories()
        monkeypatch.setitem(registry._pack_factories, "org", packs[constructor])
        with (
            Resolver.from_records(
                [{"name": "Horizon Logistics"}], domain="org", name="name", cache=False
            ) as base,
            base.augment(
                [{"name": "Riverside Freight"}],
                link_on=["name"],
                on_miss="mint",
                cache=False,
            ) as augmented,
        ):
            assert base.resolve("Horizon Logistic").is_spelling_correction
            # A pack that takes one file gets that of the loaded data.
            added = () if constructor == "single" else ("Riverside Freight",)
            for name in ("Horizon Logistics", *added):
                result = augmented.resolve(name[:-1])
                assert result.entity_id == augmented.resolve(name).entity_id
                assert result.is_spelling_correction

    def test_overlay_gives_no_scoring_files(self, tmp_path: Path) -> None:
        with (
            Resolver.from_records(
                [{"name": "Horizon Logistics"}], domain="org", name="name", cache=False
            ) as base,
            base.augment(
                [{"name": "Horizon Logistics", "other": "Copper Finch"}],
                link_on=["name"],
                add_aliases="other",
                cache=False,
            ) as augmented,
        ):
            paths = [
                shutil.copytree(pack.load_path, tmp_path / str(number))
                for number, pack in enumerate(augmented._selection.packs)
            ]
        metadata = json.loads((paths[1] / "metadata.json").read_text())
        metadata["artifacts"]["calibrator"] = "calibrator.json"
        (paths[1] / "metadata.json").write_text(json.dumps(metadata))
        (paths[1] / "calibrator.json").write_text("not a calibrator")
        with Resolver.from_datapacks(datapack_paths=paths) as resolver:
            assert resolver.resolve("Coper Finch").entity_id == "org/0"

    def test_exact_punctuated_names_and_short_aliases(self) -> None:
        canonical = "C&A Foundation"
        aliases = [
            "CAF",
            "CEEC/NIS Unspecified",
            "Omidyar Network Fund, Inc.",
            "African Export\u2013Import Bank",
            "915",
        ]
        with Resolver.from_records(
            [
                {
                    "id": "foundation",
                    "name": canonical,
                    "aliases": [*aliases, "CEECNIS Unspecified"],
                },
            ],
            domain="org",
            name="name",
            id="id",
            aliases="aliases",
            cache=False,
        ) as resolver:
            for query in [canonical, *aliases]:
                result = resolver.resolve(query)
                assert result.entity_id == "org/foundation", query
                assert result.match_tier == MatchTier.EXACT_NAME, query
            assert resolver.resolve("0915").status == ResolutionStatus.NO_MATCH

            entity = resolver.resolve(canonical, include_entity=True).entity
            assert entity is not None
            normalizer = TextNormalizer(ORG_NORMALIZATION_PROFILE)
            assert {name.value: name.value_norm for name in entity.names} == {
                name: normalizer.normalize(name) for name in [canonical, *aliases]
            }

    @pytest.mark.parametrize("cell", ["list", "array", "array_with_pandas_na"])
    def test_duplicates_in_list_and_scalar_alias_columns(self, cell: str) -> None:
        pd = pytest.importorskip("pandas")
        np = pytest.importorskip("numpy")
        missing = pd.NA if cell == "array_with_pandas_na" else None
        aliases = ["Norfund", "NORFUND AS", missing]
        records = pd.DataFrame(
            [
                {
                    "id": "fund",
                    "name": "Norwegian Investment Fund",
                    # Parquet and Arrow reads hold list cells as numpy arrays.
                    "aliases": aliases
                    if cell == "list"
                    else np.array(aliases, dtype=object),
                    "duplicate": "  NORFUND  ",
                }
            ]
        )
        with Resolver.from_records(
            records,
            domain="org",
            name="name",
            id="id",
            aliases=["aliases", "duplicate"],
            cache=False,
        ) as resolver:
            for alias in ("Norfund", "NORFUND AS"):
                result = resolver.resolve(alias, include_entity=True)
                assert result.entity_id == "org/fund"
                assert result.match_tier == MatchTier.EXACT_NAME
                assert result.entity is not None
                assert {
                    name.value for name in result.entity.names if name.kind == "alias"
                } == {"Norfund", "NORFUND AS"}

    def test_alias_shared_with_another_org_canonical_name(self) -> None:
        with Resolver.from_records(
            [
                {"id": "one", "name": "C&A Foundation"},
                {"id": "two", "name": "Second Org", "alias": "C&A Foundation"},
            ],
            domain="org",
            name="name",
            id="id",
            aliases="alias",
            cache=False,
        ) as resolver:
            result = resolver.resolve("C&A Foundation")
            assert {c.entity_id for c in result.candidates} == {"org/one", "org/two"}

    def test_alias_shared_with_country_code_is_ambiguous(self, tmp_path: Path) -> None:
        geo = _write_geo_base(tmp_path, include_ecuador=True)
        records = [{"name": "European Commission", "alias": "EC"}]
        org = build_byod_pack(
            records=records,
            schema=RecordSchema.resolve(records, name="name", aliases="alias"),
            domain="org",
            namespace="org",
            pack_type="base",
            on_miss="mint",
            cache=False,
        )
        with Resolver.from_datapacks(datapack_paths=[geo, org.pack_dir]) as resolver:
            result = resolver.resolve("EC")
            assert result.is_ambiguous
            assert {c.entity_id for c in result.candidates} == {"geo/ECU", "org/0"}

    @pytest.mark.parametrize("legacy", [False, True])
    def test_augment_links_punctuated_name(self, tmp_path: Path, legacy: bool) -> None:
        name = "C&A Foundation, Inc."
        records = [{"id": "foundation", "name": name}]
        if legacy:
            builder = OrgDataPackBuilder(output_dir=tmp_path)
            with builder:
                builder.create_database()
                builder.add_entity(
                    "org/foundation", "org.foundation", name, "c&a foundation"
                )
                builder.finalize()
                builder.build_metadata(datapack_id="org-base", source_datasets=["test"])
            base = Resolver.from_datapacks(datapack_paths=[tmp_path])
        else:
            base = Resolver.from_records(
                records, domain="org", name="name", id="id", cache=False
            )
        with (
            base,
            base.augment(
                [{"label": [name, "CAF"]}],
                link_on=["name"],
                add_aliases="label",
                cache=False,
            ) as augmented,
        ):
            assert augmented.resolve("CAF").entity_id == "org/foundation"

    @pytest.mark.parametrize(
        ("label", "as_array"),
        [
            ("Acme Inc.", False),
            # No display name matches; the current key's hit beats the legacy one.
            ("ACME, INC", False),
            ("Acme  Inc.", False),
            ("ACME, INC", True),
        ],
    )
    def test_exact_name_precedes_legacy_suffix_match(
        self, label: str, as_array: bool
    ) -> None:
        records: Any = [{"label": [label, "Telltale"]}]
        if as_array:
            np = pytest.importorskip("numpy")
            pd = pytest.importorskip("pandas")
            records = pd.DataFrame([{"label": np.array([label, "Telltale"])}])
        with (
            Resolver.from_records(
                [{"id": "bare", "name": "Acme"}, {"id": "inc", "name": "Acme Inc."}],
                domain="org",
                name="name",
                id="id",
                cache=False,
            ) as base,
            base.augment(
                records,
                link_on=["name"],
                add_aliases="label",
                on_miss="error",
                cache=False,
            ) as augmented,
        ):
            assert augmented.resolve("Telltale").entity_id == "org/inc"

    def test_duplicate_alias_in_a_row_and_across_augmentations(self) -> None:
        records = [{"id": "one", "name": "Foundation", "alias": ["C&A", "CA"]}]
        with Resolver.from_records(
            records, domain="org", name="name", id="id", aliases="alias", cache=False
        ) as resolver:
            result = resolver.resolve("CA", include_entity=True)
            assert result.entity_id == "org/one"
            assert result.entity is not None
            assert [n.value for n in result.entity.names if n.kind == "alias"] == [
                "C&A"
            ]
            with resolver.augment(
                [{"label": ["Foundation", name]} for name in ("X&YZ", "XYZ")],
                link_on=["name"],
                add_aliases="label",
                cache=False,
            ) as augmented:
                assert augmented.resolve("XYZ").entity_id == "org/one"

    def test_legacy_punctuation_collision_uses_original_spelling(
        self, tmp_path: Path
    ) -> None:
        with OrgDataPackBuilder(output_dir=tmp_path) as builder:
            builder.create_database()
            builder.add_entity(
                "org/punct", "org.foundation", "C&A Foundation", "c&a foundation"
            )
            builder.add_entity(
                "org/plain", "org.foundation", "CA Foundation", "ca foundation"
            )
            builder.finalize()
            builder.build_metadata(datapack_id="org-base", source_datasets=["test"])
        with (
            Resolver.from_datapacks(datapack_paths=[tmp_path]) as base,
            base.augment(
                [{"label": ["C&A Foundation", "Telltale"]}],
                link_on=["name"],
                add_aliases="label",
                on_miss="error",
                cache=False,
            ) as augmented,
        ):
            assert augmented.resolve("Telltale").entity_id == "org/punct"
