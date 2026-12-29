"""Aliases of groups with frozen members resolve to the records of those groups.

``tests/api/test_groups.py`` covers their members.
"""

import pytest

# ---------------------------------------------------------------------------
# Snapshot entity resolution tests
# ---------------------------------------------------------------------------

_SNAPSHOT_CASES = [
    ("EU27", "groups/EU27_2020"),
    ("EU28", "groups/EU28"),
    ("EU15", "groups/EU15"),
    ("G8", "groups/G8"),
    ("BRIC", "groups/BRIC"),
]


@pytest.mark.integration
@pytest.mark.parametrize(
    "alias,expected_id", _SNAPSHOT_CASES, ids=[c[0] for c in _SNAPSHOT_CASES]
)
def test_snapshot_alias_resolves_to_expected_entity(
    group_resolver,  # type: ignore[no-untyped-def]
    alias: str,
    expected_id: str,
) -> None:
    """Each snapshot alias resolves to its expected entity_id."""
    result = group_resolver.resolve(alias)
    assert result.is_resolved, (
        f"{alias!r}: expected RESOLVED but got status={result.status.value!r}"
    )
    assert result.entity_id == expected_id, (
        f"{alias!r}: expected {expected_id!r} but got {result.entity_id!r}"
    )
