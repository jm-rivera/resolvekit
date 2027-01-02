"""Shipped modules versus user data in the code-alias merge rule and code lookup."""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, closing, contextmanager
from pathlib import Path

import pytest

import resolvekit
from resolvekit import (
    AmbiguousResolutionError,
    ResolvekitWarning,
    Resolver,
    UnknownOutputError,
)
from resolvekit._core import module_registry
from resolvekit._core.byod.build import build_byod_pack
from resolvekit._core.byod.intake import RecordSchema
from resolvekit._core.module_registry import get_module_path

_SKIPPED_CODES = {
    # "NA" is a missing-value marker, and no index holds Namibia under it.
    "NA",
    # Withdrawn from ISO 3166, and the Olympic code of Antigua and Barbuda.
    "ANT",
}


def _country_codes(resolver: Resolver) -> dict[str, str]:
    codes: dict[str, str] = {}
    for record in resolver._runner.store_for_domain("geo").list_entities_by_type(
        "geo.country"
    ):
        for code in record.codes:
            if code.system in {"iso2", "iso3"}:
                codes.setdefault(code.value.upper(), record.entity_id)
    return {code: eid for code, eid in codes.items() if code not in _SKIPPED_CODES}


def test_shipped_aliases_leave_country_codes_resolved() -> None:
    # Takes about two seconds: one resolve per iso2 and iso3 code.
    resolver = resolvekit.default()
    codes = _country_codes(resolver)
    assert {"AUS", "CAF", "NCL", "EC", "TL"} <= codes.keys()
    got = {code: resolver.resolve(code).entity_id for code in codes}
    assert {c: eid for c, eid in got.items() if eid != codes[c]} == {}


@contextmanager
def _user_base_pack(alias: str) -> Iterator[Path]:
    records = [{"name": "Example Commission", "alias": alias}]
    yield build_byod_pack(
        records=records,
        schema=RecordSchema.resolve(records, name="name", aliases="alias"),
        domain="org",
        namespace="org",
        pack_type="base",
        on_miss="mint",
        cache=False,
    ).pack_dir


@contextmanager
def _user_overlay_pack(alias: str) -> Iterator[Path]:
    with (
        Resolver.from_modules(module_ids=["org.governments"], warm=False) as org,
        org.augment(
            [{"oecd:agency": "NOR:7", "labels": [alias]}],
            link_on=["oecd:agency"],
            add_aliases="labels",
            cache=False,
            on_miss="error",
        ) as augmented,
    ):
        # augment() serves one domain, so reuse its overlay beside a geo module.
        # Its private directory lives only while the resolver is open.
        yield augmented._loaded_overlays[-1].base_path


@pytest.mark.parametrize(
    ("user_pack", "alias_owner"),
    [
        # Composes into one store with the shipped org modules.
        (_user_base_pack, "org/0"),
        (_user_overlay_pack, "org/oecd:agency:NOR:7"),
    ],
)
def test_user_alias_beside_shipped_modules_conflicts_with_code(
    user_pack: Callable[[str], AbstractContextManager[Path]], alias_owner: str
) -> None:
    shipped: list[str | Path] = [
        get_module_path(m) for m in ("geo.countries", "org.governments")
    ]
    with Resolver.from_datapacks(datapack_paths=shipped, warm=False) as resolver:
        assert resolver.resolve("AUS").entity_id == "country/AUS"
    with (
        user_pack("AUS") as pack,
        Resolver.from_datapacks(
            datapack_paths=[*shipped, pack], warm=False
        ) as resolver,
    ):
        result = resolver.resolve("AUS")
        assert result.is_ambiguous
        assert {"country/AUS", alias_owner} <= {c.entity_id for c in result.candidates}


@pytest.mark.parametrize("context", [{"country": "BR"}, {"country": "FR"}, {}])
def test_a_list_number_is_no_name_of_a_ministry(context: dict[str, object]) -> None:
    """The OECD's list gives "1" as the acronym of 25 Brazilian ministries."""
    with Resolver.from_modules(module_ids=["org.governments"], warm=False) as r:
        ids = {c.entity_id for c in r.resolve("1", context=context).candidates}
    assert not any(eid.startswith("org/oecd:agency:BRA:") for eid in ids)


@pytest.mark.parametrize("code", ["DEM", "DEM9"])
def test_user_codes_in_explicit_only_systems_match_bare_text(code: str) -> None:
    # "DEM" takes the code-shape lookup, "DEM9" the org exact code source.
    with Resolver.from_records(
        [{"id": "d", "name": "Democratic Party", "code": code}],
        domain="org",
        name="name",
        id="id",
        codes={"fec:party": "code"},
        cache=False,
        warm=False,
    ) as resolver:
        assert resolver.resolve(code).entity_id == "org/d"


def test_user_code_in_explicit_only_system_collides_with_other_system() -> None:
    records = [
        {"name": "First", "party": "COM", "country": None},
        {"name": "Second", "party": None, "country": "COM"},
    ]
    # to= takes the code-shape lookup, which must see the fec:party row.
    with (
        Resolver.from_records(
            records,
            domain="org",
            name="name",
            codes={"fec:party": "party", "iso3": "country"},
            cache=False,
            warm=False,
        ) as resolver,
        pytest.raises(AmbiguousResolutionError),
    ):
        resolver.resolve("COM", to="iso3")


@pytest.mark.parametrize(
    ("module_id", "edited", "expected"),
    [
        ("org.political_parties", False, None),
        # The ID of a shipped module on other data, and shipped data under another ID.
        ("org.political_parties", True, "politicalParty/DemocraticParty"),
        ("acme.parties", False, "politicalParty/DemocraticParty"),
    ],
)
def test_only_unchanged_copies_of_shipped_modules_get_their_rules(
    module_id: str, edited: bool, expected: str | None, tmp_path: Path
) -> None:
    pack = tmp_path / "copy"
    shutil.copytree(get_module_path("org.political_parties"), pack)
    if edited:
        with closing(sqlite3.connect(pack / "entities.sqlite")) as database:
            database.execute("PRAGMA user_version = 77")
    metadata = json.loads((pack / "metadata.json").read_bytes())
    metadata |= {"module_id": module_id, "checksums": None}
    (pack / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    with Resolver.from_datapacks(datapack_paths=[pack], warm=False) as resolver:
        assert resolver.resolve("DEM").entity_id == expected


def test_the_manifest_digest_can_be_missing_or_in_capitals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entries = []
    for module_id, path, entry in module_registry.iter_manifest_entries():
        kept = {key: entry[key] for key in entry if key != "checksums"}
        if module_id == "org.political_parties":
            kept["checksums"] = {"sqlite": entry["checksums"]["sqlite"].upper()}
        entries.append((module_id, path, kept))
    monkeypatch.setattr(module_registry, "iter_manifest_entries", lambda: iter(entries))
    ids = ["org.political_parties", "geo.countries"]
    with Resolver.from_modules(module_ids=ids, warm=False) as resolver:
        assert resolver.resolve("DEM").entity_id is None
        assert resolver.resolve_id("Kenya") == "country/KEN"


_BUILD_FIELDS = (
    "prominence",
    "country_code",
    "source",
    "source_reference",
    "raw_entity_type",
    "source_class_family",
    "snapshot",
)


@pytest.mark.parametrize("value", ["high", 9.0])
def test_columns_named_like_build_fields_belong_to_the_user(value: object) -> None:
    def answers(resolver: Resolver) -> list[object]:
        texts = ["Dominica", "Dominca", "Domin", "Congo"]
        return [
            *(resolver.resolve(text).candidates for text in texts),
            *(resolver.suggest(text) for text in texts),
        ]

    row = {"iso3": "DMA", **dict.fromkeys(_BUILD_FIELDS, value)}
    options = {"link_on": ["iso3"], "cache": False}
    with (
        Resolver.from_modules(module_ids=["geo.countries"], warm=False) as base,
        base.augment(
            [row | {"source": "old"}], add_attrs=[*_BUILD_FIELDS], **options
        ) as first,
        first.augment(
            [{"iso3": "DMA", "source": value}], add_attrs=["source"], **options
        ) as own,
    ):
        for name in _BUILD_FIELDS:
            assert own.resolve("Dominica", to=name) == value
            assert own.bulk(values=["Dominica", "France"], to=name) == [value, None]
            context = {"attributes": {name: value}}
            assert own.resolve_id("Dominica", context=context) == "country/DMA"
            assert own.resolve_id("France", context=context) is None
        shipped, record = (r.entity("country/DMA") for r in (base, own))
        assert record.attributes == shipped.attributes | dict.fromkeys(
            _BUILD_FIELDS, value
        )
        assert record.prominence == shipped.prominence is not None
        assert record.country_code is None
        assert answers(own) == answers(base)


def test_build_fields_are_not_outputs_or_hints() -> None:
    modules = ["geo.countries", "geo.regions", "org.political_parties"]
    with Resolver.from_modules(module_ids=modules, warm=False) as resolver:
        assert resolver.resolve("France", to="centroid_lat") == "46.227638"
        assert resolver.entity("country/FRA").attributes.keys() == {
            "centroid_lat",
            "centroid_lon",
            "continent",
        }
        for name in _BUILD_FIELDS:
            with pytest.raises(UnknownOutputError):
                resolver.resolve("France", to=name)
            with pytest.warns(ResolvekitWarning, match=name):
                resolver.resolve("France", context={"attributes": {name: "x"}})


def test_the_same_files_open_as_shipped_and_as_user_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    one: list[str | Path] = [get_module_path("geo.countries")]
    # Two modules share one composed file. The second round finds it in the cache.
    for paths in 2 * (one, [*one, get_module_path("geo.continents")]):
        with Resolver.from_datapacks(datapack_paths=paths, warm=False) as resolver:
            france = resolver.entity("country/FRA")
            assert france.prominence is not None
            assert "prominence" not in france.attributes
        with monkeypatch.context() as patch:
            patch.setattr(module_registry, "get_pinned_digests", dict)
            with Resolver.from_datapacks(datapack_paths=paths, warm=False) as resolver:
                own = resolver.entity("country/FRA")
        assert own.prominence is None
        assert own.attributes["prominence"] == france.prominence
        assert own.attributes["source"] == "datacommons"


def test_user_rows_composed_with_shipped_rows_keep_their_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    records = [{"name": "Example Party", "country_code": "US", "source": "mine"}]
    pack = build_byod_pack(
        records=records,
        schema=RecordSchema.resolve(
            records, name="name", attrs=["country_code", "source"]
        ),
        domain="org",
        namespace="org",
        pack_type="base",
        on_miss="mint",
        cache=False,
    )
    paths = [get_module_path("org.political_parties"), pack.pack_dir]
    with Resolver.from_datapacks(datapack_paths=paths, warm=False) as resolver:
        own = resolver.entity("org/0")
        assert own.attributes == {"country_code": "US", "source": "mine"}
        assert own.country_code is None
        records = resolver._runner.store_for_domain("org").list_entities_by_type(
            "org.political_party"
        )
        parties = [party for party in records if party != own]
        assert {party.country_code for party in parties} == {"US", "PR"}
        assert not any(party.attributes for party in parties)


def test_organizations_of_one_country_have_its_code() -> None:
    codes = {
        "Siemens AG": "DE",
        "Carnival Corporation": "PA",  # Where it is registered.
        "Japan International Cooperation Agency": "JP",
        "Libertarian Party": "US",
        "UK Office for National Statistics": "GB",
        "UNICEF": None,
    }
    with Resolver.auto(domains=["org"]) as resolver:
        for name, code in codes.items():
            # A country in the context does not leave them out.
            entity_id = resolver.require_id(name, context={"country": "US"})
            assert resolver.entity(entity_id).country_code == code, name
        companies = resolver._runner.store_for_domain("org").list_entities_by_type(
            "org.company"
        )
        assert all(company.country_code for company in companies)
