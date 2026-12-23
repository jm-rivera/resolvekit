"""One provider code or DCID on two records still names one entity."""

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
import yaml

import resolvekit.builder
from resolvekit import Resolver
from resolvekit.builder.oecd_curation import _CURATION_YAML
from resolvekit.core.linking.record_links import (
    SHARES_CODE_PREFIX,
    drop_shared_codes,
    follow_successors,
    shares_code_relation,
)
from resolvekit.core.model import EntityRecord, RelationRecord

if TYPE_CHECKING:
    from resolvekit.core.store import EntityStore

_DATA = Path(resolvekit.builder.__file__).parent / "data"
CROSSWALK = {
    code: entity_id
    for code, entity_id in yaml.safe_load(
        (_DATA / "oecd_crosswalk.yaml").read_text(encoding="utf-8")
    )["providers"].items()
    if entity_id
}
CURATED = yaml.safe_load(_CURATION_YAML.read_text(encoding="utf-8"))["provider_codes"]


@pytest.fixture(scope="module")
def auto() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as resolver:
        yield resolver


@pytest.fixture(scope="module")
def org() -> Iterator[Resolver]:
    with Resolver.auto(domains=["org"], warm=False) as resolver:
        yield resolver


@pytest.fixture(scope="module")
def geo() -> Iterator[Resolver]:
    with Resolver.auto(domains=["geo"], warm=False) as resolver:
        yield resolver


def test_the_crosswalk_has_23_codes() -> None:
    assert len(CROSSWALK) == 23
    assert set(CROSSWALK) <= set(CURATED)


@pytest.mark.parametrize(("code", "entity_id"), CROSSWALK.items())
def test_crosswalk_code_keeps_its_answer_without_a_domain(
    auto: Resolver, geo: Resolver, code: str, entity_id: str
) -> None:
    for resolver in (auto, geo):
        assert resolver.resolve_id(code, from_system="oecd:provider") == entity_id
        entity = resolver.entity(**{"oecd:provider": code})
        assert entity is not None
        assert entity.entity_id == entity_id


@pytest.mark.parametrize(("code", "entity_id"), CURATED.items())
def test_curated_record_carries_its_provider_code(
    auto: Resolver, code: str, entity_id: str
) -> None:
    store = auto.store_for("geo" if entity_id.startswith("DAC/") else "org")
    entity = store.get_entity(entity_id)
    assert entity is not None
    assert entity.code("oecd:provider") == code


def test_org_domain_finds_every_crosswalk_provider(org: Resolver) -> None:
    for code in CROSSWALK.keys() - {"918"}:
        found = org.resolve_id(code, from_system="oecd:provider")
        assert found == CURATED[code]


def test_eu_institutions_carry_the_provider_code(auto: Resolver) -> None:
    assert auto.resolve_id("EU Institutions") == "DAC/EUInstitutions"
    assert auto.resolve("EU Institutions", to="oecd:provider") == "918"


def test_augment_links_on_provider_codes(org: Resolver, geo: Resolver) -> None:
    rows = [{"oecd:provider": code, "mine": f"x{code}"} for code in CROSSWALK]
    for base, expected in ((geo, CROSSWALK), (org, CURATED)):
        report = base.augment(
            rows,
            link_on=["oecd:provider"],
            add_codes=["mine"],
            return_report=True,
            cache=False,
        )
        assert report.ambiguous == 0
        with report.resolver as resolver:
            for code in CROSSWALK:
                if base is org and code == "918":
                    continue
                found = resolver.resolve_id(f"x{code}", from_system="mine")
                assert found == expected[code]


def test_shared_code_does_not_match_bare_text(auto: Resolver, org: Resolver) -> None:
    # 807 is North Macedonia's ISO number and UNEP's provider code.
    assert auto.resolve_id("807") == "country/MKD"
    assert org.resolve_id("807") is None


@pytest.mark.parametrize(
    ("name", "entity_id", "dcid"),
    [
        ("CIF", "org/oecd:provider:1011", "ClimateInvestmentFunds"),
        ("AIIB", "org/oecd:agency:1024:1", "AsianInfrastructureInvestmentBank"),
        ("IsDB", "IslamicDevelopmentBank", "IslamicDevelopmentBank"),
    ],
)
def test_record_kept_for_a_duplicate_has_its_dcid(
    auto: Resolver, name: str, entity_id: str, dcid: str
) -> None:
    assert auto.resolve_id(name) == entity_id
    assert auto.resolve(name, to="dcid") == dcid
    # The DCID itself still names the Data Commons record.
    assert auto.resolve_id(dcid, from_system="dcid") == dcid


@pytest.mark.parametrize(
    ("name", "code"), [("AIIB", "1024"), ("EBRD", "990"), ("IsDB", "976")]
)
def test_record_kept_for_a_provider_has_its_code(
    auto: Resolver, name: str, code: str
) -> None:
    assert auto.resolve(name, to="oecd:provider") == code
    assert (
        auto.resolve_id(code, from_system="oecd:provider")
        == f"org/oecd:provider:{code}"
    )


@pytest.mark.parametrize(
    ("names", "entity_id"),
    [
        (("CIF", "Climate Investment Funds"), "org/oecd:provider:1011"),
        (("MIGA", "Multilateral Investment Guarantee Agency"), "org/oecd:provider:902"),
        (("GGGI",), "org/oecd:provider:1313"),
        (
            ("Banque de développement islamique", "Islamic Development Bank"),
            "IslamicDevelopmentBank",
        ),
    ],
)
def test_every_name_of_an_institution_reaches_one_record(
    auto: Resolver, names: tuple[str, ...], entity_id: str
) -> None:
    for name in names:
        result = auto.resolve(name, as_result=True)
        ids = {result.entity_id, *(c.entity_id for c in result.candidates)}
        assert entity_id in ids, name


def _record(entity_id: str, **owners: str) -> EntityRecord:
    return EntityRecord(
        entity_id=entity_id,
        entity_type="org.igo",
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


def test_shared_codes_point_to_a_record_with_that_code(auto: Resolver) -> None:
    for domain in ("geo", "org"):
        store = auto.store_for(domain)
        for system in ("dcid", "oecd:provider"):
            for entity_id in sorted(set(CURATED.values())):
                entity = store.get_entity(entity_id)
                for relation in entity.relations if entity else ():
                    if relation.relation_type != f"{SHARES_CODE_PREFIX}{system}":
                        continue
                    owner = auto.entity(relation.target_id) or auto.entity(
                        dcid=relation.target_id
                    )
                    assert owner is not None
                    assert entity is not None
                    assert owner.code(system) == entity.code(system)


def test_records_that_point_at_each_other_keep_the_code() -> None:
    records = {"a": _record("a", dcid="b"), "b": _record("b", dcid="a")}
    assert drop_shared_codes("dcid", ["a", "b"], records) == ["a", "b"]
    assert drop_shared_codes("dcid", ["a"], {"a": _record("a", dcid="a")}) == ["a"]


def test_code_the_caller_adds_matches_as_bare_text() -> None:
    """UNDP shares its own provider code, but this one is the caller's."""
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
        assert own.resolve_id("77123") == "UNDP"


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
