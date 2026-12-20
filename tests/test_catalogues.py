"""Offline tests for the bundled development finance catalogue."""

import json
import socket
from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path

import pytest

import resolvekit
from resolvekit.core.model import MatchTier, ResolutionStatus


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
            entity = development_finance.entity(dcid=record["dcid"])
        else:
            entity = development_finance.entity(**{"undata:org": record["undata_org"]})
        assert entity is not None, record["id"]
        assert entity.entity_id == entity_id
        assert entity.canonical_name == record["name"]
        for label in [record["name"], *record["aliases"]]:
            result = development_finance.resolve(label, as_result=True)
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
                **{"undata:org": record["undata_org"]}
            )
            assert un_entity is not None
            assert un_entity.entity_id == entity_id

    imf = development_finance.entity(
        **{"undata:org": "undata/INTERNATIONAL_ORGANIZATION-ORG200010"}
    )
    assert imf is not None
    assert imf.entity_id == "dfo_graph/InternationalMonetaryFund"
    adb = development_finance.entity(dac="915")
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
    result = development_finance.resolve(text, as_result=True)
    assert result.entity_id == f"dfo_graph/{dcid}"
    assert result.match_tier == MatchTier.EXACT_NAME


def test_catalogue_ambiguous_alias_and_code_near_miss(
    development_finance: resolvekit.Resolver,
) -> None:
    result = development_finance.resolve("World Bank", as_result=True)
    assert result.is_ambiguous
    assert {
        candidate.entity_id
        for candidate in result.candidates
        if candidate.match_tier == MatchTier.EXACT_NAME
    } == {
        "dfo_graph/InternationalBankForReconstructionAndDevelopment",
        "dfo_graph/InternationalDevelopmentAssociation",
    }

    assert (
        development_finance.resolve("0915", as_result=True).status
        == ResolutionStatus.NO_MATCH
    )
