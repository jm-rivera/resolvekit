"""Offline tests for the bundled development finance catalogue."""

import json
import socket
from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path

import pytest

import resolvekit
from resolvekit._core.model import MatchTier, ResolutionStatus


@pytest.fixture(scope="module")
def development_finance(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[resolvekit.Resolver]:
    with pytest.MonkeyPatch.context() as monkeypatch:
        cache: Path = tmp_path_factory.mktemp("catalogue-cache")
        monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(cache))

        def unexpected_connection(*args, **kwargs):
            pytest.fail("The bundled catalogue attempted a network connection")

        monkeypatch.setattr(socket.socket, "connect", unexpected_connection)
        with resolvekit.catalogues.development_finance() as resolver:
            yield resolver


def test_catalogue_codes_round_trip(development_finance: resolvekit.Resolver) -> None:
    source = files("resolvekit.catalogues").joinpath("data", "development_finance.json")
    records = json.loads(source.read_text(encoding="utf-8"))
    assert len(records) == 255
    assert sum("dcid" in record for record in records) == 252
    assert sum("undata_org" in record for record in records) == 11
    assert sum("dcid" in record and "undata_org" in record for record in records) == 8

    for record in records:
        entity_id = f"dfo_graph/{record['id']}"
        if "dcid" in record:
            entity = development_finance.entity(record["dcid"], from_system="dcid")
        else:
            entity = development_finance.entity(
                record["undata_org"], from_system="undata:org"
            )
        assert entity is not None, record["id"]
        assert entity.entity_id == entity_id
        assert entity.canonical_name == record["name"]
        for label in [record["name"], *record["aliases"]]:
            result = development_finance.resolve(label)
            assert entity_id in {c.entity_id for c in result.candidates}, label
        assert entity.codes_dict == {
            system: record[column]
            for system, column in (
                ("dcid", "dcid"),
                ("dac", "dac_code"),
                ("undata:org", "undata_org"),
            )
            if record.get(column) is not None
        }
        if "undata_org" in record:
            un_entity = development_finance.entity(
                record["undata_org"], from_system="undata:org"
            )
            assert un_entity is not None
            assert un_entity.entity_id == entity_id

    imf = development_finance.entity(
        "undata/INTERNATIONAL_ORGANIZATION-ORG200010", from_system="undata:org"
    )
    assert imf is not None
    assert imf.entity_id == "dfo_graph/InternationalMonetaryFund"
    ida = development_finance.entity("905", from_system="dac")
    assert ida is not None
    assert ida.entity_id == "dfo_graph/InternationalDevelopmentAssociation"
    adb = development_finance.entity("915", from_system="dac")
    assert adb is not None
    assert adb.entity_id == "dfo_graph/AsianDevelopmentBank"


@pytest.mark.parametrize(
    ("text", "dcid"),
    [
        ("EC", "EuropeanCommission"),
        ("C&A Foundation", "LaudesFoundation"),
        ("African Export\u2013Import Bank", "AfricanExportImportBank"),
        ("FCDO", "ForeignCommonwealthAndDevelopmentOffice"),
        ("all recipients", "DACAllRecipients"),
        (
            "United Nations Security Council",
            "undata/INTERNATIONAL_ORGANIZATION-ORG700030",
        ),
    ],
)
def test_catalogue_exact_labels(
    development_finance: resolvekit.Resolver, text: str, dcid: str
) -> None:
    result = development_finance.resolve(text)
    assert result.entity_id == f"dfo_graph/{dcid}"
    assert result.match_tier == MatchTier.EXACT_NAME


def test_catalogue_ambiguous_alias_and_code_near_miss(
    development_finance: resolvekit.Resolver,
) -> None:
    result = development_finance.resolve("World Bank")
    assert result.is_ambiguous
    assert {
        candidate.entity_id
        for candidate in result.candidates
        if candidate.match_tier == MatchTier.EXACT_NAME
    } == {
        "dfo_graph/InternationalBankForReconstructionAndDevelopment",
        "dfo_graph/InternationalDevelopmentAssociation",
    }

    assert development_finance.resolve("0915").status == ResolutionStatus.NO_MATCH


def test_statistical_areas_offline(tmp_path, monkeypatch):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("RESOLVEKIT_OFFLINE", "1")
    source = files("resolvekit.catalogues").joinpath(
        "data", "china_statistical_areas_2023.json"
    )
    records = json.loads(source.read_text(encoding="utf-8"))
    assert len(records) == 1326
    with resolvekit.catalogues.china_statistical_areas_2023() as resolver:
        for record in records:
            area = resolver.entity(record["code"], from_system="cn:nbs:2023")
            assert area is not None
            assert area.entity_id == "cn_nbs_2023/" + record["code"]
            assert area.codes_dict["dcid"] == record["dcid"]
            assert area.attributes["as_of"] == "2023-06-30"
            assert record["code"].startswith(area.attributes["parent_code"])
        assert (
            resolver.resolve("Wanghai Community").entity_id
            == "cn_nbs_2023/150702008008"
        )


def test_registry_codes_require_a_system_for_colliding_values():
    resolver = resolvekit.default()
    for system, code, expected in [
        ("fec:party", "COM", "politicalParty/CommunistParty"),
        ("wb:ids:counterpart", "948", "Entente_Council"),
    ]:
        assert resolver.resolve(code, from_system=system).entity_id == expected
        assert resolver.resolve(code).entity_id != expected
    assert resolver.resolve("COM").entity_id == "country/COM"
    for cik in ("52988", "0000052988"):
        assert (
            resolver.resolve(cik, from_system="sec:cik").entity_id
            == "figi/BBG019C1BQS3"
        )


def test_no_party_stands_for_a_missing_value():
    with resolvekit.Resolver.from_modules(
        module_ids=["org.political_parties"], warm=False
    ) as resolver:
        # "None" itself is on the blocklist, and a misspelt "Unknown" is not.
        assert not resolver.resolve("Unknow").is_resolved
        for code in ("NNE", "OTH", "UNK"):
            assert not resolver.resolve(code, from_system="fec:party").is_resolved
        for text in ("None", "Other", "Unknown"):
            hits = resolver.suggest(text)
            assert text not in {hit.canonical_name for hit in hits}


def test_custom_registry_collision_preserved_on_code_conversion():
    with resolvekit.Resolver.from_records(
        [
            {"name": "First", "party": "COM", "country": None},
            {"name": "Second", "party": None, "country": "COM"},
        ],
        name="name",
        codes={"fec:party": "party", "iso3": "country"},
        cache=False,
    ) as resolver:
        assert resolver.resolve("COM").is_ambiguous
        with pytest.raises(resolvekit.AmbiguousResolutionError):
            resolver.resolve("COM", to="iso3")


def test_existing_short_cik_keys_stay_addressable():
    with resolvekit.Resolver.from_records(
        [
            {"name": "Short key", "cik": "52988"},
            {"name": "Padded key", "cik": "0000052988"},
        ],
        domain="org",
        name="name",
        codes={"sec:cik": "cik"},
        cache=False,
    ) as resolver:
        for code, expected in [("52988", "Short key"), ("0000052988", "Padded key")]:
            entity = resolver.entity(code, from_system="sec:cik")
            assert entity is not None and entity.canonical_name == expected
            assert resolver.resolve_id(code, from_system="sec:cik") == entity.entity_id


def test_short_cik_diagnostics_use_stored_code():
    with resolvekit.Resolver.auto(domains=["org"]) as resolver:
        hits = resolver.diagnostics.inspect("52988").exact_code_matches
        assert any(
            hit.entity_id == "figi/BBG019C1BQS3" and hit.matched_value == "0000052988"
            for hit in hits
        )
