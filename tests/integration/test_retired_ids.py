"""IDs of records that joined another record of the same organization."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

import resolvekit
from resolvekit import Crosswalk, Resolver
from resolvekit.core.errors import DataModuleNotFoundError
from resolvekit.core.linking.retired import retired_ids
from resolvekit.evals import Case, Dataset

DATA = Path(resolvekit.__file__).parent / "_data"
UNICEF = "org/oecd:provider:963"


@pytest.fixture(scope="module")
def auto() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as resolver:
        yield resolver


def test_every_replacement_ships_and_no_retired_id_does() -> None:
    shipped = set()
    for path in DATA.glob("*/*/entities.sqlite"):
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            shipped.update(
                row[0] for row in db.execute("SELECT entity_id FROM entities")
            )
    assert {row.replacement for row in retired_ids().values()} <= shipped
    assert not shipped & retired_ids().keys()


@pytest.mark.parametrize(
    ("old_id", "entity_id"),
    [
        ("UN_Children_Fund", UNICEF),
        ("undata-geo/G00601300", UNICEF),
        ("dc/s/WorldBank", "undata-geo/G00700300"),
        ("c/s/2", "groups/OECD.DAC"),
        ("East_African_Community", "EastAfricanCommunity"),
    ],
)
def test_an_old_id_finds_the_record_that_replaced_it(
    auto: Resolver, old_id: str, entity_id: str
) -> None:
    entity = auto.entity(old_id)
    assert entity is not None
    assert entity.entity_id == entity_id
    for text in (old_id, old_id.upper()):
        assert auto.resolve_id(text) == entity_id
    assert auto.resolve_id(old_id, from_system="dcid") == entity_id


def test_the_code_of_an_old_record_finds_its_replacement(auto: Resolver) -> None:
    # The provider record has the agency code 963:1 of UNICEF.
    assert auto.resolve_id("1022:4", from_system="oecd:agency") == UNICEF


def test_a_crosswalk_can_name_an_old_id(auto: Resolver) -> None:
    crosswalk = Crosswalk.from_dict({"Reviewed": "UN_Children_Fund"})
    rows = auto.bulk(values=["Reviewed"], crosswalk=crosswalk, to=None)
    assert [row.entity_id for row in rows.source] == [UNICEF]


def test_a_parent_can_be_an_old_id(auto: Resolver) -> None:
    for parent in ("org/oecd:provider:1016", "GreenClimateFund"):
        result = auto.resolve_id(
            "Private Sector Facility",
            domain="org",
            context={"parent_ids": [parent]},
        )
        assert result == "org/oecd:agency:1016:2"


def test_a_candidate_can_be_an_old_id(auto: Resolver) -> None:
    candidates = ["country/FRA", "undata-geo/G00601300"]
    assert auto.snap(query="UNICEF", candidates=candidates) == UNICEF


def test_an_evaluation_names_the_replacement_of_an_expected_id(auto: Resolver) -> None:
    case = Case("UNICEF", expected="UN_Children_Fund", id="old")
    report = Dataset(cases=[case], pack_id="org").evaluate(auto)
    assert report.rows[0].passed is False
    assert UNICEF in report.rows[0].issues[0]


@pytest.mark.parametrize("module", ["org.providers", "org.lenders"])
def test_an_old_module_name_raises_an_error_with_the_new_name(module: str) -> None:
    with pytest.raises(DataModuleNotFoundError, match=r"org\.institutions"):
        Resolver.from_modules(module_ids=[module])


@pytest.mark.parametrize(
    "kind", ["org.development_finance_provider", "org.lending_entity"]
)
def test_an_old_type_raises_an_error_with_the_new_name(
    auto: Resolver, kind: str
) -> None:
    for call in (
        lambda: auto.resolve("UNICEF", prefer_types=kind),
        lambda: auto.resolve("UNICEF", context={"entity_types": [kind]}),
        lambda: auto.suggest("UNI", entity_type=kind),
        lambda: auto.within("EU", entity_type=[kind]),
    ):
        with pytest.raises(ValueError, match=r"org\.institution\b"):
            call()
