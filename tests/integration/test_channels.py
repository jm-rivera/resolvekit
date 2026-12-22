"""The OECD channels of delivery: codes, parents, provider links and loading."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

import resolvekit
from resolvekit import Resolver
from resolvekit.builder.oecd_dac import load_workbook_channels
from resolvekit.core.api.loading.module_catalog import ON_REQUEST_MODULE_IDS
from resolvekit.core.errors import UnknownCodeSystemError
from resolvekit.core.linking.record_links import shared_code_owners
from resolvekit.core.model import ResolutionStatus
from scripts.build.build_channels import build_channels

PACK = Path(resolvekit.__file__).parent / "_data" / "org" / "channels"
WORKBOOK = {row["code"]: row for row in load_workbook_channels()}
PROVIDER_LINKS = {
    code: row["provider"] for code, row in WORKBOOK.items() if "provider" in row
}
BUNDLED = [
    module.module_id
    for module in resolvekit.modules()
    if module.distribution == "bundled"
]


def _channel(code: str) -> str:
    return f"org/oecd:channel:{code}"


def _content(database: Path) -> list[list[tuple[Any, ...]]]:
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as db:
        return [
            sorted(db.execute(f"SELECT * FROM {table}"), key=repr)
            for table in ("entities", "names", "codes", "relations")
        ]


@pytest.fixture(scope="module")
def channels() -> Iterator[Resolver]:
    with Resolver.from_modules(module_ids=["org.channels"], warm=False) as resolver:
        yield resolver


@pytest.fixture(scope="module")
def everything() -> Iterator[Resolver]:
    """Every bundled module, with the channels beside the institutions."""
    with Resolver.from_modules(module_ids=BUNDLED, warm=False) as resolver:
        yield resolver


@pytest.fixture(scope="module")
def auto() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as resolver:
        yield resolver


def test_the_workbook_extract_is_complete() -> None:
    assert len(WORKBOOK) == 413
    assert len(PROVIDER_LINKS) == 26
    assert PROVIDER_LINKS["41114"] == "959"


def test_every_workbook_code_resolves_to_one_channel(everything: Resolver) -> None:
    found = {
        code: everything.resolve_id(code, from_system="oecd:channel")
        for code in WORKBOOK
    }
    assert found == {code: _channel(code) for code in WORKBOOK}


def test_every_workbook_name_finds_its_channel(channels: Resolver) -> None:
    missed = []
    for code, row in WORKBOOK.items():
        for key in ("name_en", "name_fr", "acronym", "acronym_fr"):
            if key not in row:
                continue
            result = channels.resolve(row[key], to=None, as_result=True)
            candidates = {candidate.entity_id for candidate in result.candidates}
            if _channel(code) not in candidates | {result.entity_id}:
                missed.append((code, row[key], result.status))
    # resolve() treats these two as placeholder text in any data. The codes work.
    assert [(code, name) for code, name, _ in missed] == [
        ("46005", "AsDF"),
        ("90000", "Other"),
    ]
    assert {status for *_, status in missed} == {ResolutionStatus.NO_MATCH}


def test_parents_exist_and_have_no_cycle() -> None:
    with closing(sqlite3.connect(PACK / "entities.sqlite")) as db:
        ids = {row[0] for row in db.execute("SELECT entity_id FROM entities")}
        edges = db.execute(
            "SELECT entity_id, target_id FROM relations WHERE relation_type = 'part_of'"
        ).fetchall()
    parents = dict(edges)
    assert len(parents) == len(edges)
    assert set(parents.values()) <= ids

    roots = ids - set(parents)
    assert roots == {_channel(f"{code}0000") for code in (1, 2, 3, 4, 6, 9)} | {
        _channel("51000")
    }
    for entity_id in ids:
        path = [entity_id]
        while path[-1] in parents:
            path.append(parents[path[-1]])
            assert len(set(path)) == len(path)


def test_parents_follow_the_workbook(channels: Resolver) -> None:
    differing = set()
    for code, row in WORKBOOK.items():
        entity = channels.entity(_channel(code))
        assert entity is not None
        parents = [
            r.target_id for r in entity.relations if r.relation_type == "part_of"
        ]
        expected = [] if row["category"] == code else [_channel(row["category"])]
        if parents != expected:
            differing.add(code)
    # The workbook gives the regional development banks category as its own parent.
    # The online list places it under multilateral organisations.
    assert differing == {"46000"}


@pytest.mark.parametrize(("code", "provider"), PROVIDER_LINKS.items())
def test_channel_links_to_the_organization_with_its_provider_code(
    auto: Resolver, everything: Resolver, code: str, provider: str
) -> None:
    entity = everything.entity(_channel(code))
    assert entity is not None
    assert entity.code("oecd:provider") == provider
    owners = shared_code_owners(entity, "oecd:provider")
    if provider == "918":
        # Both owners are records of the geo domain, so org has no answer.
        assert owners == {"DAC/EUInstitutions", "EuropeanUnion"}
    else:
        found = auto.resolve_id(provider, from_system="oecd:provider", domain="org")
        assert found in owners


def test_provider_codes_keep_their_answer_beside_the_channels(
    auto: Resolver, everything: Resolver
) -> None:
    for provider in PROVIDER_LINKS.values():
        assert everything.resolve_id(
            provider, from_system="oecd:provider"
        ) == auto.resolve_id(provider, from_system="oecd:provider")


def test_only_donor_channels_have_a_provider_code(channels: Resolver) -> None:
    # The workbook has rows for these two, 917 and 919, that are not donor codes.
    for code in ("42001", "42004"):
        entity = channels.entity(_channel(code))
        assert entity is not None
        assert entity.code("oecd:provider") is None


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("United Nations Development Programme", "41114"),
        ("Programme des Nations Unies pour le développement", "41114"),
        ("PNUD", "41114"),
        ("Doctors Without Borders", "21029"),
        ("Médecins Sans Frontières", "21029"),
        ("Provider Government", "11000"),
        ("Donor Government", "11000"),
        ("Afr.DB", "46002"),
        ("Department of Economic and Social Affairs", "41208"),
        ("World Bank Group", "44000"),
        ("IMF", "43000"),
    ],
)
def test_channel_names_match_exactly(channels: Resolver, name: str, code: str) -> None:
    result = channels.resolve(name, to=None, as_result=True, min_tier="exact")
    assert result.entity_id == _channel(code)


def test_a_name_of_two_channels_is_ambiguous(channels: Resolver) -> None:
    result = channels.resolve("Central Government", to=None, as_result=True)
    assert result.entity_id is None
    assert {c.entity_id for c in result.candidates} == {
        _channel("11001"),
        _channel("12001"),
    }


@pytest.mark.parametrize(
    ("name", "code"), [("UNDP", "41114"), ("WFP", "41140"), ("World Bank", "44000")]
)
@pytest.mark.parametrize("modules", [["org.providers", "org.channels"], BUNDLED])
def test_a_channel_and_an_institution_can_be_told_apart(
    name: str, code: str, modules: list[str]
) -> None:
    with Resolver.from_modules(module_ids=modules, warm=False) as resolver:
        plain = resolver.resolve(name, to=None, as_result=True)
        # org.providers has no record called World Bank.
        if (name, len(modules)) != ("World Bank", 2):
            assert plain.entity_id is None
        chosen = resolver.resolve_id(name, prefer_types="org.channel")
        assert chosen == _channel(code)
        assert resolver.resolve_id(code, from_system="oecd:channel") == _channel(code)


def test_channels_load_only_on_request(auto: Resolver) -> None:
    assert "org.channels" in ON_REQUEST_MODULE_IDS
    with Resolver.auto(domains=["org"], warm=False) as org:
        for resolver in (auto, org):
            assert "org.channels" not in resolver.info.data_versions["org"]
            with pytest.raises(UnknownCodeSystemError):
                resolver.resolve("41114", from_system="oecd:channel")


def test_bundled_pack_matches_a_rebuild(tmp_path: Path) -> None:
    build_channels(tmp_path / "channels", data_version="2026.12")
    assert _content(tmp_path / "channels" / "entities.sqlite") == _content(
        PACK / "entities.sqlite"
    )


def test_provider_codes_need_no_other_organization_pack() -> None:
    """The statistics record owns these codes even without the organization's."""
    with (
        Resolver.from_modules(
            module_ids=["org.channels", "geo.regions", "geo.countries"], warm=False
        ) as mixed,
        Resolver.from_modules(
            module_ids=["geo.regions", "geo.countries"], warm=False
        ) as geo,
    ):
        for code in ("901", "915", "959", "988"):
            expected = geo.resolve_id(code, from_system="oecd:provider")
            assert expected is not None
            assert mixed.resolve_id(code, from_system="oecd:provider") == expected
