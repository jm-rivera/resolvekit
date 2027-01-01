"""One provider code on two records still names one entity."""

from collections.abc import Iterator
from datetime import date
from typing import TYPE_CHECKING, cast

import pytest

from resolvekit import Resolver
from resolvekit._core.linking.record_links import (
    drop_shared_codes,
    follow_successors,
    shares_code_relation,
)
from resolvekit._core.model import EntityRecord, ReasonCode, RelationRecord

if TYPE_CHECKING:
    from resolvekit._core.store import EntityStore


@pytest.fixture(scope="module")
def auto() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as resolver:
        yield resolver


@pytest.fixture(scope="module")
def org() -> Iterator[Resolver]:
    with Resolver.auto(domains=["org"], warm=False) as resolver:
        yield resolver


def test_the_european_union_has_one_record(auto: Resolver) -> None:
    for name in ("EU", "European Union", "EU Institutions", "European Commission"):
        assert auto.resolve_id(name) == "EuropeanUnion"
        assert auto.resolve(name, to="oecd:provider") == "918"
    for code, system in (("918", "oecd:provider"), ("918:1", "oecd:agency")):
        assert auto.resolve_id(code, from_system=system) == "EuropeanUnion"
    for retired in ("DAC/EUInstitutions", "org/oecd:agency:918:1"):
        entity = auto.entity(retired)
        assert entity is not None
        assert entity.entity_id == "EuropeanUnion"


def test_the_world_bank_has_its_institutions(auto: Resolver) -> None:
    bank = "undata-geo/G00700300"
    assert auto.resolve_id("World Bank") == bank
    for name in ("IBRD", "IDA", "IFC", "MIGA"):
        assert auto.resolve_id(name) != bank
        parents = auto.related(name, relation="subsidiary_of")
        assert [parent.entity_id for parent in parents] == [bank]


def test_organizations_have_names_in_other_languages(auto: Resolver) -> None:
    un, wfp = auto.resolve_id("United Nations"), auto.resolve_id("WFP")
    for text in ("ONU", "Naciones Unidas", "Nations unies"):
        assert auto.resolve_id(text) == un
    assert auto.resolve_id("AGNU") == "UN_General_Assembly"
    assert auto.resolve("WFP", to="name:fr") == "Programme alimentaire mondial"
    assert auto.resolve_id("Programme alimentaire mondial") == wfp
    [link] = auto.parse("un rapport de l'ONU et la bid").entities
    assert (link.surface, link.entity_id) == ("ONU", un)


def test_part_of_a_name_is_the_organization_with_the_shortest(auto: Resolver) -> None:
    # Names of the FAO and UNESCO begin in the same way, and go on.
    text = "Organización de las Naciones"
    assert auto.resolve_id(text) == auto.bulk([text])[0].entity_id == "groups/UN"
    assert auto.resolve_id("Organización de las Naciones para la") is None


def test_names_near_those_of_an_organization_keep_their_owner(auto: Resolver) -> None:
    for text, code in (
        ("América Latina y el Caribe", "m49/419"),
        ("l'Asie du Sud-Est", "m49/035"),
        ("Amérique latine et les Caraïbes", "m49/419"),
        ("南非共和国", "country/ZAF"),
        ("ADF", "org/oecd:provider:914"),
    ):
        assert auto.resolve_id(text) == code


@pytest.mark.parametrize(
    ("module", "dcid", "chinese", "other"),
    [
        # The West African Development Bank and the East African one, the G20 and the G24.
        (
            "org.institutions",
            "West_African_Development_Bank",
            "西非开发银行",
            "东非开发银行",
        ),
        (
            "geo.continental_unions",
            "undata-geo/G00500390",
            "二十国集团",
            "二十四国集团",
        ),
    ],
)
def test_one_chinese_character_makes_another_organization(
    module: str, dcid: str, chinese: str, other: str
) -> None:
    with Resolver.from_modules(module_ids=[module]) as base:
        rows = [{"dcid": dcid, "chinese": chinese}]
        with base.augment(rows, link_on=["dcid"], add_aliases="chinese") as own:
            assert own.resolve_id(chinese) is not None
            assert own.resolve_id(other) is None


def test_an_account_code_is_no_acronym(auto: Resolver) -> None:
    # The first three are codes of funds in the list of the Inter-American Development
    # Bank. The others are short forms that mean something else outside their donor.
    for text in ("MSF", "ICE", "WEF", "TAF", "Art"):
        assert auto.resolve(text).entity_id is None
    fund = "Small Enterprise Investment Fund"
    assert auto.resolve_id(fund) == "org/oecd:agency:909:16"


@pytest.mark.parametrize(
    ("acronym", "country", "entity_id"),
    [
        ("MAG", "EC", "org/oecd:agency:ECU:2"),  # Ministry of Agriculture
        ("DOE", "US", "org/oecd:agency:USA:20"),  # Department of Energy
    ],
)
def test_an_acronym_needs_the_country_if_the_full_name_does(
    auto: Resolver, acronym: str, country: str, entity_id: str
) -> None:
    for context in ({}, {"country": "GB"}):
        result = auto.resolve(acronym, context=context)
        assert result.reasons == (ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY,)
        assert [c.entity_id for c in result.candidates] == [entity_id]
    assert auto.resolve_id(acronym, context={"country": country}) == entity_id


def test_an_acronym_identifies_an_agency_with_a_name_of_its_own(
    auto: Resolver,
) -> None:
    # USDA is a "Department of Agriculture", and the one of the United States.
    agencies = {"USDA": "USA:2", "GIZ": "DEU:52", "HMRC": "GBR:15"}
    for acronym, code in agencies.items():
        found = auto.resolve_id(acronym, context={"country": "KE"})
        assert found == f"org/oecd:agency:{code}"


def test_shared_code_does_not_match_bare_text(auto: Resolver, org: Resolver) -> None:
    # 807 is North Macedonia's ISO number and UNEP's provider code.
    assert auto.resolve_id("807") is None
    assert org.resolve_id("807") is None


def test_a_provider_code_names_one_record_in_every_domain(
    auto: Resolver, org: Resolver
) -> None:
    for name, code in (("AIIB", "1024"), ("EBRD", "990"), ("UNICEF", "963")):
        for resolver in (auto, org):
            entity_id = f"org/oecd:provider:{code}"
            assert resolver.resolve(name, to="oecd:provider") == code
            assert resolver.resolve_id(code, from_system="oecd:provider") == entity_id


def _record(entity_id: str, **owners: str) -> EntityRecord:
    return EntityRecord(
        entity_id=entity_id,
        entity_type="org.institution",
        canonical_name=entity_id,
        canonical_name_norm=entity_id,
        relations=[
            RelationRecord(relation_type=shares_code_relation(system), target_id=owner)
            for system, owner in owners.items()
        ],
    )


def test_drop_shared_codes_needs_the_owner_and_the_system() -> None:
    records = {"a": _record("a", dcid="b"), "b": _record("b"), "c": _record("c")}
    assert drop_shared_codes("dcid", ["a", "b"], records) == ["b"]
    assert drop_shared_codes("dcid", ["a", "c"], records) == ["a", "c"]
    assert drop_shared_codes("other", ["a", "b"], records) == ["a", "b"]


def test_records_that_point_at_each_other_keep_the_code() -> None:
    records = {"a": _record("a", dcid="b"), "b": _record("b", dcid="a")}
    assert drop_shared_codes("dcid", ["a", "b"], records) == ["a", "b"]
    assert drop_shared_codes("dcid", ["a"], {"a": _record("a", dcid="a")}) == ["a"]


def test_code_the_caller_adds_matches_as_bare_text() -> None:
    """The shipped provider codes need ``from_system``, but this one is the caller's."""
    with (
        Resolver.auto(domains=["org"], warm=False) as base,
        base.augment(
            [{"dcid": "UNDP", "oecd:provider": "77123"}],
            link_on=["dcid"],
            add_codes=["oecd:provider"],
            cache=False,
            on_miss="error",
        ) as own,
    ):
        assert own.resolve_id("77123") == "org/oecd:provider:959"


def test_successor_that_is_not_loaded_is_not_returned() -> None:
    closed = _record("closed").model_copy(
        update={
            "valid_until": date(2020, 1, 1),
            "relations": [RelationRecord(relation_type="succeeded_by", target_id="x")],
        }
    )

    class Store:
        def get_entity(self, entity_id: str) -> EntityRecord | None:
            return closed if entity_id == "closed" else None

    store = cast("EntityStore", Store())
    found = follow_successors(["closed"], store=store, as_of=date(2021, 1, 1))
    assert found == ["closed"]
