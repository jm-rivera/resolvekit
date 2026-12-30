"""Former names and successors of aid agencies."""

from collections.abc import Iterator
from itertools import product

import pytest

from resolvekit import Resolver

OPIC = "org/oecd:agency:USA:22"
DFC = "org/oecd:agency:USA:34"
DFID = "org/oecd:agency:GBR:1"
FCDO = "org/oecd:agency:GBR:17"
SIDA_AUTHORITY = "org/oecd:agency:SWE:6"
SIDA = "org/oecd:agency:SWE:1"
IFU = "org/oecd:agency:DNK:3"
IFC = "org/oecd:provider:903"


@pytest.fixture(scope="module")
def auto() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as resolver:
        yield resolver


@pytest.mark.parametrize(
    ("text", "as_of", "expected"),
    [
        (text, as_of, expected)
        for texts, answers in (
            (
                ("OPIC", "Overseas Private Investment Corporation"),
                (
                    (None, OPIC),
                    ("2019-12-19", OPIC),
                    ("2019-12-20", DFC),
                    ("2019-12-21", DFC),
                ),
            ),
            (
                ("DFID", "Department for International Development"),
                ((None, DFID), ("2020-09-01", DFID), ("2020-09-02", FCDO)),
            ),
            (
                ("Swedish International Development Authority",),
                ((None, SIDA_AUTHORITY), ("1995-07-01", SIDA)),
            ),
            # The agency of today, and not its predecessor or the word for AIDS in
            # the French and Spanish names of the Global Fund.
            (
                ("Sida", "SIDA"),
                ((None, SIDA), ("1995-07-01", SIDA), ("1990-01-01", None)),
            ),
        )
        for text in texts
        for as_of, expected in answers
    ],
)
def test_a_closed_agency_is_followed_by_its_successor(
    auto: Resolver, text: str, as_of: str | None, expected: str | None
) -> None:
    context = {"as_of": as_of} if as_of else None
    assert auto.resolve_id(text, context=context) == expected


@pytest.mark.parametrize(
    ("as_of", "expected"),
    [(None, OPIC), ("2019-12-19", OPIC), ("2019-12-20", DFC)],
)
def test_opic_code_is_followed_by_dfc(
    auto: Resolver, as_of: str | None, expected: str
) -> None:
    context = {"as_of": as_of} if as_of else None
    found = auto.resolve_id("USA:22", from_system="oecd:agency", context=context)
    assert found == expected


def test_dfc_is_the_same_on_every_date(auto: Resolver) -> None:
    for context in (None, {"as_of": "2019-12-19"}, {"as_of": "2024-01-01"}):
        name = "International Development Finance Corporation"
        assert auto.resolve_id(name, context=context) == DFC


def test_bulk_follows_the_successor(auto: Resolver) -> None:
    names = ["OPIC", "IFU", "NA"]
    assert list(
        auto.bulk(
            values=names,
            context={"as_of": "2025-12-31"},
            to="oecd:agency",
            on_no_match="null",
        )
    ) == [
        "USA:34",
        "DNK:3",
        None,
    ]


@pytest.mark.parametrize("as_of", [None, "2020-01-01", "2026-01-01"])
def test_renamed_agency_keeps_its_code(auto: Resolver, as_of: str | None) -> None:
    context = {"as_of": as_of} if as_of else None
    assert auto.resolve("IFU", to="oecd:agency", context=context) == "DNK:3"
    assert auto.resolve_id("Impact Fund Denmark", context=context) == IFU


def test_cdc_group_is_british_international_investment(auto: Resolver) -> None:
    assert auto.resolve("CDC Group", to="oecd:agency") == "GBR:2"


@pytest.mark.parametrize(
    ("text", "country", "expected"),
    [
        # Part of "CDC Group", and of a US data source's name.
        ("CDC", None, None),
        ("CDC", "US", None),
        ("CDC", "GB", "org/oecd:agency:GBR:2"),
        # Part of German agency names, and of the Black Sea bank's.
        ("für", None, None),
        ("SEA", None, None),
        # Complete names, also contained in names of other agencies.
        ("FMO", None, "org/oecd:agency:NLD:5"),
        ("CDP", None, "org/oecd:agency:ITA:16"),
        ("KFW", None, "org/oecd:agency:DEU:2"),
        # A company name is not an agency's.
        ("BHP", None, "figi/BBG001S5YBT2"),
    ],
)
def test_three_letters_inside_an_agency_name_need_its_donor(
    auto: Resolver, text: str, country: str | None, expected: str | None
) -> None:
    context = {"country": country} if country else None
    assert auto.resolve_id(text, context=context) == expected


def test_ifu_is_never_the_international_finance_corporation() -> None:
    contexts = [
        None,
        {"country": "US"},
        {"country": "DK"},
        {"parent_ids": ["country/KEN"]},
        {"entity_types": ["org.institution"]},
        {"as_of": "2030-01-01"},
    ]
    domains = [None, "org", ["geo", "org"]]
    with Resolver.auto(warm=False) as resolver:
        for text, context, domain in product(
            ["IFU", "ifu", "Ifu", "I.F.U.", "(IFU)", "IFU Denmark"], contexts, domains
        ):
            result = resolver.resolve(text, context=context, domain=domain)
            found = {result.entity_id, *(c.entity_id for c in result.candidates)}
            assert IFC not in found, (text, context, domain)


def test_ifc_still_resolves(auto: Resolver) -> None:
    assert auto.resolve_id("IFC") == IFC


def test_three_letters_of_a_longer_name_do_not_match(auto: Resolver) -> None:
    """EAU, for the Emirates, is in the French name of their Red Crescent."""
    for context in ({"country": "ARE"}, {"parent_ids": ["country/ARE"]}):
        result = auto.resolve("EAU", context=context)
        assert result.entity_id is None
        assert result.candidates[0].entity_id == "org/oecd:agency:ARE:22"


def test_another_donors_abbreviation_does_not_win(auto: Resolver) -> None:
    """BIN abbreviates a Hungarian agency and is part of the names of Emirati ones."""
    result = auto.resolve("BIN", context={"country": "ARE"})
    assert result.status == "ambiguous"


@pytest.mark.parametrize("name", ["INV Holdings", "BIN Group"])
def test_three_letters_still_find_the_callers_own_organization(name: str) -> None:
    with (
        Resolver.auto(domains=["org"], warm=False) as base,
        base.augment(
            [{"name": name}],
            link_on=["name"],
            on_miss="mint",
            namespace="mine",
            cache=False,
        ) as own,
    ):
        expected = own.resolve_id(name)
        assert expected is not None
        found = own.resolve(name[:3])
        assert expected in {found.entity_id, *(c.entity_id for c in found.candidates)}
