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


def _candidate(entity_id: str, tier: MatchTier) -> Candidate:
    return Mock(entity_id=entity_id, sources=[Mock(match_tier=tier)])


@pytest.mark.parametrize(
    ("ids", "dup_tier", "kept"),
    [
        # Linked pair: the Data Commons record gives way to the OECD agency.
        (
            ["AsianInfrastructureInvestmentBank", "org/oecd:agency:1024:1"],
            MatchTier.EXACT_NAME,
            ["org/oecd:agency:1024:1"],
        ),
        # Target absent: nothing to collapse onto.
        (
            ["AsianInfrastructureInvestmentBank", "org/oecd:provider:1024"],
            MatchTier.EXACT_NAME,
            ["AsianInfrastructureInvestmentBank", "org/oecd:provider:1024"],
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
    for pair in org_same_as().items():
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
        # and Innovation unit, by fuzzy search; the bank's exact alias wins.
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
