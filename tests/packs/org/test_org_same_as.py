"""The org same-as crosswalk collapses duplicate records of one institution."""

from unittest.mock import Mock

import pytest

import resolvekit
from resolvekit.core.model import (
    Candidate,
    MatchTier,
    ResolutionContext,
    ResolutionStatus,
)
from resolvekit.packs.org.constraints.same_as import OrgSameAsConstraint, org_same_as
from scripts.data_maintenance.propose_org_same_as import (
    DATA_ROOT,
    OECD_PREFIXES,
    load_names,
    match_reasons,
)


def _pairs() -> list[tuple[str, str]]:
    return [(dup, kept) for dup, ids in org_same_as().items() for kept in ids]


def _candidate(entity_id: str, tier: MatchTier) -> Candidate:
    return Mock(entity_id=entity_id, sources=[Mock(match_tier=tier, signals={})])


@pytest.mark.parametrize(
    ("ids", "dup_tier", "kept"),
    [
        # Linked pair: the Data Commons record gives way to the OECD agency.
        (
            ["AsianInfrastructureInvestmentBank", "org/oecd:agency:1024:1"],
            MatchTier.EXACT_NAME,
            ["org/oecd:agency:1024:1"],
        ),
        # A record can give way to either of two.
        (
            ["AsianInfrastructureInvestmentBank", "org/oecd:provider:1024"],
            MatchTier.EXACT_NAME,
            ["org/oecd:provider:1024"],
        ),
        # The target is absent, so nothing collapses.
        (
            ["AdaptationFund", "org/oecd:provider:1024"],
            MatchTier.EXACT_NAME,
            ["AdaptationFund", "org/oecd:provider:1024"],
        ),
        # A DCID typed directly keeps its record.
        (
            ["AsianInfrastructureInvestmentBank", "org/oecd:agency:1024:1"],
            MatchTier.EXACT_CODE,
            ["AsianInfrastructureInvestmentBank", "org/oecd:agency:1024:1"],
        ),
        # Linked pair surviving on the Data Commons side.
        (
            ["org/oecd:provider:976", "IslamicDevelopmentBank"],
            MatchTier.EXACT_NAME,
            ["IslamicDevelopmentBank"],
        ),
        # Unlinked pair: the constraint keeps both.
        (
            ["IslamicDevelopmentBank", "org/oecd:agency:976:7"],
            MatchTier.EXACT_NAME,
            ["IslamicDevelopmentBank", "org/oecd:agency:976:7"],
        ),
    ],
)
def test_constraint_drops_linked_duplicate(
    ids: list[str], dup_tier: MatchTier, kept: list[str]
) -> None:
    candidates = [
        _candidate(ids[0], dup_tier),
        _candidate(ids[1], MatchTier.EXACT_NAME),
    ]
    result = OrgSameAsConstraint().apply(
        Mock(), ResolutionContext(), candidates, Mock(), Mock()
    )
    assert [c.entity_id for c in result] == kept


def test_every_committed_pair_shares_a_name() -> None:
    records = load_names(DATA_ROOT)
    for pair in _pairs():
        oecd_ids = [eid for eid in pair if eid.startswith(OECD_PREFIXES)]
        assert len(oecd_ids) == 1, pair
        (dc_id,) = set(pair) - set(oecd_ids)
        has_dcid, dc_names = records[dc_id]
        assert has_dcid, pair
        assert match_reasons(dc_names, records[oecd_ids[0]][1]), pair


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("AIIB", "org/oecd:agency:1024:1"),
        ("EBRD", "org/oecd:agency:990:1"),
        # "IsDB" also finds org/oecd:agency:976:7, IsDB's Science, Technology
        # and Innovation unit, by fuzzy search. The bank's exact alias wins.
        ("IsDB", "IslamicDevelopmentBank"),
        ("Islamic Development Bank", "IslamicDevelopmentBank"),
    ],
)
def test_bank_queries_resolve_to_one_record(query: str, expected: str) -> None:
    result = resolvekit.default().resolve(query, as_result=True)
    assert result.status == ResolutionStatus.RESOLVED
    assert result.entity_id == expected


def test_data_commons_id_still_resolves_to_its_own_record() -> None:
    result = resolvekit.default().resolve(
        "AsianInfrastructureInvestmentBank", as_result=True
    )
    assert result.entity_id == "AsianInfrastructureInvestmentBank"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Adaptation Fund", "org/oecd:provider:1012"),
        ("Bezos Earth Fund", "org/oecd:provider:1646"),
        # The text is the Data Commons id as well as a name of both records.
        ("UNAIDS", "org/oecd:provider:971"),
    ],
)
def test_uncoded_provider_folds_into_its_coded_twin(query: str, expected: str) -> None:
    result = resolvekit.default().resolve(query, as_result=True)
    ids = {result.entity_id, *(c.entity_id for c in result.candidates)}
    assert expected in ids
    assert not ids & {k for k, v in _pairs() if v == expected}


@pytest.mark.parametrize("tier", [MatchTier.FTS, MatchTier.FUZZY])
def test_duplicate_stays_when_its_twin_matches_less_well(tier: MatchTier) -> None:
    candidates = [
        _candidate("ArabFundAFESD", MatchTier.EXACT_NAME),
        _candidate("org/oecd:provider:921", tier),
    ]
    result = OrgSameAsConstraint().apply(
        Mock(), ResolutionContext(), candidates, Mock(), Mock()
    )
    assert result == candidates


@pytest.mark.parametrize(
    ("query", "expected"),
    [("FADES", "org/oecd:provider:921"), ("Wellcome", "org/oecd:provider:1628")],
)
def test_names_of_a_duplicate_reach_the_kept_record(query: str, expected: str) -> None:
    result = resolvekit.default().resolve(query, as_result=True)
    assert result.entity_id == expected


def test_provider_pairs_share_a_full_name_and_have_one_coded_side() -> None:
    records = load_names(DATA_ROOT)
    for pair in _pairs():
        provider = [eid for eid in pair if eid.startswith("org/oecd:provider:")]
        if not provider:
            continue
        reasons = match_reasons(records[pair[0]][1], records[pair[1]][1])
        assert any(reason.startswith("name: ") for reason in reasons), pair


def test_reporting_categories_are_not_paired() -> None:
    linked = {eid for pair in _pairs() for eid in pair}
    assert not linked & {"UNAGENCIES", "OtherArabAgencies"}


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "European Bank for Reconstruction and Development",
            "org/oecd:provider:990",
        ),
        ("Asian Infrastructure Investment Bank", "org/oecd:provider:1024"),
    ],
)
def test_bank_named_in_full_has_one_provider_record(name: str, expected: str) -> None:
    provider = "org.development_finance_provider"
    resolver = resolvekit.default()
    assert resolver.resolve_id(name, prefer_types=provider) == expected
    assert resolver.resolve_id(name, context={"entity_types": {provider}}) == expected
