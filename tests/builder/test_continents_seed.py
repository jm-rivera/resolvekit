"""Tests for the geo.continents seed source and built datapack."""

from __future__ import annotations

from pathlib import Path

import pytest

from resolvekit.builder.module_catalog import module_entry
from resolvekit.builder.sources.seed.continents import CONTINENTS, ENTITY_TYPE


def test_nine_continent_entries() -> None:
    """Seven geographic continents, the Americas (Q828) and World (m49/001)."""
    assert len(CONTINENTS) == 9


def test_continent_entity_ids_format() -> None:
    m49_exceptions = {"m49/001"}
    for entry in CONTINENTS:
        if entry.entity_id in m49_exceptions:
            continue
        assert entry.entity_id.startswith("wikidataId/Q"), (
            f"{entry.entity_id!r} does not start with 'wikidataId/Q'"
        )


def test_wikidata_qids_match_entity_ids() -> None:
    """A wikidataId/ entry ends in its Q-ID. World (m49/001) is exempt."""
    for entry in CONTINENTS:
        if not entry.entity_id.startswith("wikidataId/"):
            continue
        expected_suffix = entry.wikidata_qid
        assert entry.entity_id.endswith(f"/{expected_suffix}"), (
            f"entity_id={entry.entity_id!r} does not end with /{expected_suffix}"
        )


def test_expected_qids_present() -> None:
    expected = {"Q15", "Q46", "Q48", "Q49", "Q18", "Q55643", "Q51", "Q828", "Q16502"}
    actual = {entry.wikidata_qid for entry in CONTINENTS}
    assert actual == expected


def test_world_seed_entry() -> None:
    world = next((e for e in CONTINENTS if e.entity_id == "m49/001"), None)
    assert world is not None, "World entry (m49/001) missing from CONTINENTS"
    assert world.canonical_name == "World"
    assert world.wikidata_qid == "Q16502"
    assert ("World", "en", "canonical") in world.names


def test_entity_type_constant() -> None:
    assert ENTITY_TYPE == "geo.continent"


def test_africa_has_dark_continent_alias() -> None:
    """The eval queries 'the Dark Continent'."""
    africa = next(e for e in CONTINENTS if e.wikidata_qid == "Q15")
    alias_values = {v for v, _, _ in africa.names}
    assert "the Dark Continent" in alias_values


def test_americas_aliases_exclude_bare_america() -> None:
    """'America' is a United States alias, so on Q828 it would make the name ambiguous."""
    americas = next(e for e in CONTINENTS if e.wikidata_qid == "Q828")
    alias_values = {v for v, _, _ in americas.names}
    assert "Americas" in alias_values or americas.canonical_name == "Americas"
    assert "America" not in alias_values


def test_geo_continents_in_catalog() -> None:
    entry = module_entry("geo.continents")
    assert entry.module_id == "geo.continents"
    assert entry.domain == "geo"
    assert "geo.continent" in entry.include_entity_types


def test_geo_continents_in_geo_entries() -> None:
    entry = module_entry("geo.continents")
    assert entry.include_in_geo


def test_geo_continents_is_bundled() -> None:
    from resolvekit.builder.module_catalog import DistributionStrategy

    entry = module_entry("geo.continents")
    assert entry.distribution is DistributionStrategy.BUNDLED


_CONTINENTS_DIR = (
    Path(__file__).parent.parent.parent
    / "src"
    / "resolvekit"
    / "_data"
    / "geo"
    / "continents"
)


@pytest.fixture(scope="module")
def continents_resolver():
    if not (_CONTINENTS_DIR / "entities.sqlite").exists():
        pytest.skip("geo.continents datapack not built yet")
    from resolvekit._core.api.resolver import Resolver

    r = Resolver.from_datapacks(datapack_paths=[_CONTINENTS_DIR])
    yield r
    r.close()


@pytest.mark.parametrize(
    "query,expected_id",
    [
        ("Africa", "wikidataId/Q15"),
        ("Europe", "wikidataId/Q46"),
        ("Asia", "wikidataId/Q48"),
        ("North America", "wikidataId/Q49"),
        ("South America", "wikidataId/Q18"),
        ("Oceania", "wikidataId/Q55643"),
        ("Antarctica", "wikidataId/Q51"),
        ("Americas", "wikidataId/Q828"),
        # Hard cases from the eval set
        ("the Dark Continent", "wikidataId/Q15"),
        ("Antartica", "wikidataId/Q51"),  # typo, must fuzzy-resolve
    ],
)
def test_continent_resolution(
    continents_resolver,
    query: str,
    expected_id: str,
) -> None:
    result = continents_resolver.resolve(query)
    assert result.entity_id == expected_id, (
        f"resolve({query!r}) -> {result.entity_id!r}, want {expected_id!r} "
        f"(status={result.status})"
    )


def test_continents_wikidata_codes(continents_resolver) -> None:
    expected_qids = {
        "wikidataId/Q15": "Q15",
        "wikidataId/Q46": "Q46",
        "wikidataId/Q48": "Q48",
        "wikidataId/Q49": "Q49",
        "wikidataId/Q18": "Q18",
        "wikidataId/Q55643": "Q55643",
        "wikidataId/Q51": "Q51",
        "wikidataId/Q828": "Q828",
    }
    for entity_id, expected_qid in expected_qids.items():
        result = continents_resolver.resolve(entity_id, include_entity=True)
        assert result.is_resolved, f"entity_id {entity_id!r} not found"
        entity = result.entity
        assert entity is not None
        wikidata_codes = [c.value for c in entity.codes if c.system == "wikidata"]
        assert wikidata_codes == [expected_qid], (
            f"{entity_id}: expected wikidata code {expected_qid!r}, got {wikidata_codes!r}"
        )
