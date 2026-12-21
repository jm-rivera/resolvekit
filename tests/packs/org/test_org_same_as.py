"""The org same-as crosswalk collapses Data Commons duplicates of OECD agencies."""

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
    load_names,
    match_reasons,
)


def _candidate(entity_id: str, tier: MatchTier) -> Candidate:
    return Mock(entity_id=entity_id, sources=[Mock(match_tier=tier)])


@pytest.mark.parametrize(
    ("ids", "dc_tier", "kept"),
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
        # Unlinked pair still ties.
        (
            ["IslamicDevelopmentBank", "org/oecd:agency:976:7"],
            MatchTier.EXACT_NAME,
            ["IslamicDevelopmentBank", "org/oecd:agency:976:7"],
        ),
    ],
)
def test_constraint_drops_linked_data_commons_candidate(
    ids: list[str], dc_tier: MatchTier, kept: list[str]
) -> None:
    candidates = [_candidate(ids[0], dc_tier), _candidate(ids[1], MatchTier.EXACT_NAME)]
    result = OrgSameAsConstraint().apply(
        Mock(), ResolutionContext(), candidates, Mock(), Mock()
    )
    assert [c.entity_id for c in result] == kept


def test_every_committed_pair_shares_a_name() -> None:
    records = load_names(DATA_ROOT)
    for dc_id, agency_id in org_same_as().items():
        assert agency_id.startswith("org/oecd:agency:")
        has_dcid, dc_names = records[dc_id]
        assert has_dcid
        assert match_reasons(dc_names, records[agency_id][1]), (dc_id, agency_id)


@pytest.mark.parametrize(
    ("query", "expected"),
    [("AIIB", "org/oecd:agency:1024:1"), ("EBRD", "org/oecd:agency:990:1")],
)
def test_linked_acronyms_resolve_to_oecd_agency(query: str, expected: str) -> None:
    result = resolvekit.default().resolve(query, as_result=True)
    assert result.status == ResolutionStatus.RESOLVED
    assert result.entity_id == expected


def test_unlinked_pair_still_ties() -> None:
    # The OECD agency 976:7 is IsDB's Science, Technology and Innovation unit,
    # a different body from the Islamic Development Bank, so it has no link.
    result = resolvekit.default().resolve("IsDB", as_result=True)
    assert result.status == ResolutionStatus.AMBIGUOUS
    assert {c.entity_id for c in result.candidates} >= {
        "IslamicDevelopmentBank",
        "org/oecd:agency:976:7",
    }


def test_data_commons_id_still_resolves_to_its_own_record() -> None:
    result = resolvekit.default().resolve(
        "AsianInfrastructureInvestmentBank", as_result=True
    )
    assert result.entity_id == "AsianInfrastructureInvestmentBank"
