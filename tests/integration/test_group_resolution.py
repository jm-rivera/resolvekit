"""Integration tests for group abbreviation resolution.

Verifies that common group names and abbreviations (EU, NATO, OECD, G7, etc.)
resolve to their expected entity IDs in the geo pack.
"""

import pytest

from resolvekit import Crosswalk, CrosswalkError
from resolvekit.core.api.resolver import ExplainedResolution
from resolvekit.core.model.result import ReasonCode, ResolutionStatus

# ---------------------------------------------------------------------------
# Parametrized resolution tests
# ---------------------------------------------------------------------------

_RESOLUTION_CASES = [
    # (input_string, expected_entity_id)
    # EU reuses the existing DC entity (EuropeanUnion, no prefix).
    ("EU", "EuropeanUnion"),
    ("European Union", "EuropeanUnion"),
    ("NATO", "groups/NATO"),
    ("N.A.T.O.", "groups/NATO"),
    # OECD reuses the existing DC entity (groups/OECD).
    ("OECD", "groups/OECD"),
    ("G7", "groups/G7"),
    ("G20", "groups/G20"),
    ("G77", "groups/G77"),
    ("ASEAN", "groups/ASEAN"),
    ("BRICS", "groups/BRICS"),
    ("MERCOSUR", "groups/MERCOSUR"),
    ("OPEC", "groups/OPEC"),
]


@pytest.mark.integration
@pytest.mark.parametrize(
    "query,expected_id", _RESOLUTION_CASES, ids=[c[0] for c in _RESOLUTION_CASES]
)
def test_group_resolves_to_expected_entity(
    group_resolver,  # type: ignore[no-untyped-def]
    query: str,
    expected_id: str,
) -> None:
    """Each group alias resolves to its expected entity_id."""
    result = group_resolver.resolve(query)
    assert result.is_resolved, (
        f"{query!r}: expected RESOLVED but got status={result.status.value!r}"
    )
    assert result.entity_id == expected_id, (
        f"{query!r}: expected {expected_id!r} but got {result.entity_id!r}"
    )


@pytest.mark.integration
def test_g7_via_members_of(group_resolver) -> None:  # type: ignore[no-untyped-def]
    """The G7 group has seven members."""
    members = group_resolver.members_of("G7", as_codes="iso3")
    assert sorted(members) == ["CAN", "DEU", "FRA", "GBR", "ITA", "JPN", "USA"]


@pytest.mark.integration
def test_oecd_does_not_resolve_to_country_starting_oec(group_resolver) -> None:  # type: ignore[no-untyped-def]
    """OECD must not resolve to any country whose code starts with OEC."""
    result = group_resolver.resolve("OECD")
    assert result.is_resolved
    eid = result.entity_id or ""
    # A country whose ISO3 is 'OEC' would have entity_id 'country/OEC...'
    assert not eid.startswith("country/OEC"), (
        f"OECD incorrectly resolved to a country entity: {eid!r}"
    )


@pytest.mark.integration
def test_g7_exact_name_and_hydration(group_resolver) -> None:  # type: ignore[no-untyped-def]
    """The bundled G7 alias is an exact match and can be hydrated."""
    result = group_resolver.resolve("G7")
    assert result.is_resolved, f"expected RESOLVED but got {result.status.value!r}"
    assert result.entity_id == "groups/G7"
    assert ReasonCode.EXACT_NAME_MATCH in result.reasons

    result_with_entity = group_resolver.resolve("G7", include_entity=True)
    assert result_with_entity.entity is not None
    assert result_with_entity.entity.entity_id == "groups/G7"


@pytest.mark.integration
def test_g7_via_resolve_explained(group_resolver) -> None:  # type: ignore[no-untyped-def]
    """resolve_explained("G7") reflects RESOLVED status in both result and scorecard."""
    explained = group_resolver.resolve_explained("G7")
    assert isinstance(explained, ExplainedResolution)
    assert explained.result.is_resolved, (
        f"expected result.is_resolved but got {explained.result.status.value!r}"
    )
    assert explained.result.entity_id == "groups/G7"
    assert ReasonCode.EXACT_NAME_MATCH in explained.result.reasons
    assert explained.scorecard.status == ResolutionStatus.RESOLVED


@pytest.mark.integration
def test_g7_resolve_cached_returns_resolved_twice() -> None:
    """Cached resolver returns RESOLVED for G7 on both calls, with at least one cache hit."""
    from resolvekit import Resolver

    with Resolver.from_modules(
        module_ids=["geo.countries", "geo.regions", "geo.continental_unions"],
        cache_size=8,
        warm=False,
    ) as resolver:
        for _ in range(2):
            result = resolver.resolve("G7", as_result=True)
            assert result.is_resolved
            assert result.entity_id == "groups/G7"
        info = resolver.diagnostics.cache.info()
        assert info is not None
        assert (info.misses, info.hits) == (1, 1)


def test_a_group_goes_through_a_crosswalk(group_resolver, tmp_path):
    """Group IDs such as "EuropeanUnion" have no slash."""
    values = ["European Union", "France"]
    result = group_resolver.bulk(values=values, to=None)
    path = tmp_path / "crosswalk.csv"
    result.to_crosswalk().to_csv(path)
    again = group_resolver.bulk(
        values=values, to=None, crosswalk=Crosswalk.from_csv(path)
    )
    assert [row.entity_id for row in again.source] == ["EuropeanUnion", "country/FRA"]

    code = Crosswalk.from_dict({"Congo": "COG"})
    with pytest.raises(CrosswalkError) as raised:
        group_resolver.bulk(values=["Congo"], to=None, crosswalk=code)
    assert raised.value.offenders == ["COG"]
