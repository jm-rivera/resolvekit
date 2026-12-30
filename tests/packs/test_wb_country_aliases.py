"""Aliases for World Bank short names, the Kingdom of the Netherlands, Taiwan,
EU Institutions, World, DAC and Euro aggregates.

The enricher tests call builder functions on a minimal SQLite database. The pack
tests resolve against the bundled geo packs.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_requires_builder_deps = pytest.mark.skipif(
    any(importlib.util.find_spec(dep) is None for dep in ("numpy", "pandas", "yaml")),
    reason="requires the data and calibration extras",
)

_GEO_DATA = Path(__file__).parent.parent.parent / "src" / "resolvekit" / "_data" / "geo"
COUNTRIES_PACK_PATH = _GEO_DATA / "countries"
REGIONS_PACK_PATH = _GEO_DATA / "regions"
CONTINENTS_PACK_PATH = _GEO_DATA / "continents"
CONTINENTAL_UNIONS_PACK_PATH = _GEO_DATA / "continental_unions"


_ENTITIES_DDL = """
    CREATE TABLE entities (
        entity_id TEXT PRIMARY KEY,
        entity_type TEXT NOT NULL,
        canonical_name TEXT NOT NULL,
        canonical_name_norm TEXT NOT NULL,
        valid_from TEXT,
        valid_until TEXT,
        attrs_json TEXT
    );
"""


def _seed_countries(conn, iso3_list: list[str]) -> None:
    """Insert minimal country rows for ``build_formal_name_contribution``."""
    rows = [
        (
            f"country/{iso3}",
            "geo.country",
            iso3,  # canonical_name placeholder
            iso3.lower(),
            None,
            None,
            None,
        )
        for iso3 in iso3_list
    ]
    conn.executemany(
        "INSERT INTO entities VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


@_requires_builder_deps
def test_formal_name_contribution_wb_country_aliases(tmp_path: Path) -> None:
    """``build_formal_name_contribution`` emits the World Bank comma-style aliases."""
    import sqlite3

    from resolvekit.builder.formal_names import build_formal_name_contribution

    db_path = tmp_path / "entities.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(_ENTITIES_DDL)
    _seed_countries(
        conn,
        ["COG", "KOR", "IRN", "YEM", "FSM", "ABW", "CUW", "SXM", "TWN"],
    )
    conn.commit()
    conn.close()

    contribution = build_formal_name_contribution(db_path)

    alias_map: dict[str, list[str]] = {}
    for row in contribution.names:
        alias_map.setdefault(row["entity_id"], []).append(row["value"])

    cog_names = alias_map.get("country/COG", [])
    assert "Congo, Rep." in cog_names, f"country/COG names: {cog_names}"
    assert "Congo, Republic of" in cog_names, f"country/COG names: {cog_names}"
    assert "Congo, Republic of the" in cog_names, f"country/COG names: {cog_names}"

    kor_names = alias_map.get("country/KOR", [])
    assert "Korea, South" in kor_names, f"country/KOR names: {kor_names}"

    irn_names = alias_map.get("country/IRN", [])
    assert "Iran, Islamic Rep." in irn_names, f"country/IRN names: {irn_names}"

    yem_names = alias_map.get("country/YEM", [])
    assert "Yemen, Rep." in yem_names, f"country/YEM names: {yem_names}"

    fsm_names = alias_map.get("country/FSM", [])
    assert "Micronesia, Fed. Sts." in fsm_names, f"country/FSM names: {fsm_names}"
    assert "Micronesia, Federated States of" in fsm_names, (
        f"country/FSM names: {fsm_names}"
    )

    abw_names = alias_map.get("country/ABW", [])
    assert "Aruba, Kingdom of the Netherlands" in abw_names, (
        f"country/ABW names: {abw_names}"
    )

    cuw_names = alias_map.get("country/CUW", [])
    assert "Curaçao, Kingdom of the Netherlands" in cuw_names, (
        f"country/CUW names: {cuw_names}"
    )

    sxm_names = alias_map.get("country/SXM", [])
    assert "Sint Maarten (Dutch part), Kingdom of the Netherlands" in sxm_names, (
        f"country/SXM names: {sxm_names}"
    )

    twn_names = alias_map.get("country/TWN", [])
    assert "Taiwan Province of China" in twn_names, f"country/TWN names: {twn_names}"


@_requires_builder_deps
def test_region_filter_contribution_deletes_g00003070(tmp_path: Path) -> None:
    """``_build_region_filter_contribution`` marks ``undata-geo/G00003070`` for deletion.

    G00003070 ("Taiwan province of China") would claim the UN long-form label as
    an exact name ahead of country/TWN. ``_REGION_NOISE_EXPLICIT_IDS`` lists it
    by ID, so a change of entity_type in a data rebuild cannot keep it.
    """
    import sqlite3

    from resolvekit.builder.pipeline.enrich import _build_region_filter_contribution

    db_path = tmp_path / "entities.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(f"""
        {_ENTITIES_DDL}
        INSERT INTO entities VALUES
            ('undata-geo/G00003070', 'geo.region',
             'Taiwan province of China', 'taiwan province of china',
             NULL, NULL, NULL);
    """)
    conn.close()

    contribution = _build_region_filter_contribution(db_path)

    assert "undata-geo/G00003070" in contribution.entity_ids_to_delete, (
        f"Expected 'undata-geo/G00003070' in entity_ids_to_delete, "
        f"got: {contribution.entity_ids_to_delete}"
    )


_COUNTRY_ALIAS_CASES = [
    # (query_string, expected_entity_id)
    ("Congo, Rep.", "country/COG"),
    ("Congo, Republic of", "country/COG"),
    ("Congo, Republic of the", "country/COG"),
    ("Korea, South", "country/KOR"),
    ("Iran, Islamic Rep.", "country/IRN"),
    ("Yemen, Rep.", "country/YEM"),
    ("Micronesia, Fed. Sts.", "country/FSM"),
    ("Micronesia, Federated States of", "country/FSM"),
    ("Aruba, Kingdom of the Netherlands", "country/ABW"),
    ("Curaçao, Kingdom of the Netherlands", "country/CUW"),
    ("Sint Maarten (Dutch part), Kingdom of the Netherlands", "country/SXM"),
    ("Taiwan Province of China", "country/TWN"),
]


@pytest.fixture(scope="module")
def countries_resolver():
    """Resolver backed solely by the bundled geo.countries pack."""
    from resolvekit._core.api.resolver import Resolver

    resolver = Resolver.from_datapacks(datapack_paths=[COUNTRIES_PACK_PATH])
    yield resolver
    resolver.close()


@pytest.fixture(scope="module")
def lite_resolver():
    """Resolver backed by the full Resolver.lite() pack set (countries + regions +
    continents + continental_unions), needed for aggregate and World cases."""
    from resolvekit._core.api.resolver import Resolver

    resolver = Resolver.from_datapacks(
        datapack_paths=[
            COUNTRIES_PACK_PATH,
            REGIONS_PACK_PATH,
            CONTINENTS_PACK_PATH,
            CONTINENTAL_UNIONS_PACK_PATH,
        ]
    )
    yield resolver
    resolver.close()


@pytest.mark.parametrize(
    "text,expected_id",
    _COUNTRY_ALIAS_CASES,
    ids=[c[0] for c in _COUNTRY_ALIAS_CASES],
)
def test_country_alias_resolves_to_expected_entity(
    countries_resolver, text: str, expected_id: str
) -> None:
    """Each WB alias resolves to the expected country/XXX entity at EXACT_NAME tier."""
    from resolvekit._core.model import MatchTier

    result = countries_resolver.resolve(text)
    assert result.is_resolved, (
        f"{text!r}: expected RESOLVED to {expected_id}, "
        f"got status={result.status} "
        f"candidates={[c.entity_id for c in result.candidates[:3]]}"
    )
    assert result.entity_id == expected_id, (
        f"{text!r}: resolved to {result.entity_id!r}, expected {expected_id!r}"
    )
    assert result.match_tier == MatchTier.EXACT_NAME, (
        f"{text!r}: expected EXACT_NAME tier, got {result.match_tier!r}"
    )


def test_taiwan_province_of_china_single_candidate(countries_resolver) -> None:
    """``Taiwan Province of China`` resolves to country/TWN with a single candidate.

    G00003070 is deleted from the pack, so the single-candidate early accept
    applies at EXACT_NAME tier.
    """
    from resolvekit._core.model import MatchTier

    result = countries_resolver.resolve("Taiwan Province of China")
    assert result.is_resolved, (
        f"Expected RESOLVED, got status={result.status} "
        f"candidates={[c.entity_id for c in result.candidates[:3]]}"
    )
    assert result.entity_id == "country/TWN"
    assert result.match_tier == MatchTier.EXACT_NAME
    assert len(result.candidates) == 1, (
        f"Expected single candidate, got {len(result.candidates)}: "
        f"{[c.entity_id for c in result.candidates]}"
    )


def test_eu_institutions_resolves_to_dac_entity(lite_resolver) -> None:
    """``EU Institutions`` resolves to DAC/EUInstitutions at EXACT_NAME tier.

    oecd_dac.py does not add the alias to EuropeanUnion. The test checks the
    tier because an FTS match could hide a second owner.
    """
    from resolvekit._core.model import MatchTier

    result = lite_resolver.resolve("EU Institutions")
    assert result.is_resolved, (
        f"Expected RESOLVED, got status={result.status} "
        f"candidates={[c.entity_id for c in result.candidates[:3]]}"
    )
    assert result.entity_id == "DAC/EUInstitutions", (
        f"Expected DAC/EUInstitutions, got {result.entity_id!r}"
    )
    assert result.match_tier == MatchTier.EXACT_NAME, (
        f"Expected EXACT_NAME, got {result.match_tier!r} "
        "(FTS could mask an incomplete fix — tier assertion is load-bearing)"
    )


def test_european_union_resolves_unchanged(lite_resolver) -> None:
    """Suppressing the EU Institutions alias leaves ``European Union`` unaffected."""
    result = lite_resolver.resolve("European Union")
    assert result.is_resolved, f"Expected RESOLVED, got status={result.status}"
    assert result.entity_id == "EuropeanUnion"


def test_world_resolves_to_m49_001(lite_resolver) -> None:
    result = lite_resolver.resolve("World")
    assert result.is_resolved, (
        f"Expected RESOLVED, got status={result.status} "
        f"candidates={[c.entity_id for c in result.candidates[:3]]}"
    )
    assert result.entity_id == "m49/001", f"Expected m49/001, got {result.entity_id!r}"


def test_dac_countries_resolves(lite_resolver) -> None:
    """``DAC countries`` resolves to DAC/DacCountries (bilateral, no EU Institutions)."""
    result = lite_resolver.resolve("DAC countries")
    assert result.is_resolved
    assert result.entity_id == "DAC/DacCountries"


@pytest.mark.parametrize(
    "text",
    ["Total DAC", "DAC Countries, Total"],
    ids=["Total DAC", "DAC Countries, Total"],
)
def test_total_dac_aliases_resolve_to_dac_members(lite_resolver, text: str) -> None:
    """``Total DAC`` / ``DAC Countries, Total`` resolve to DAC/DacMembers (with EU Institutions)."""
    result = lite_resolver.resolve(text)
    assert result.is_resolved, (
        f"{text!r}: expected RESOLVED, got status={result.status}"
    )
    assert result.entity_id == "DAC/DacMembers", (
        f"{text!r}: resolved to {result.entity_id!r}, expected DAC/DacMembers"
    )


def test_euro_area_ea_resolves_to_eurozone(lite_resolver) -> None:
    result = lite_resolver.resolve("Euro Area (EA)")
    assert result.is_resolved, f"Expected RESOLVED, got status={result.status}"
    assert result.entity_id == "groups/Eurozone"


@pytest.mark.parametrize(
    "text",
    ["Non-DAC countries", "Non-DAC"],
    ids=["Non-DAC countries", "Non-DAC"],
)
def test_nondac_aliases_resolve_to_oecd_nondac(lite_resolver, text: str) -> None:
    result = lite_resolver.resolve(text)
    assert result.is_resolved, (
        f"{text!r}: expected RESOLVED, got status={result.status}"
    )
    assert result.entity_id == "groups/OECD.NonDAC", (
        f"{text!r}: resolved to {result.entity_id!r}, expected groups/OECD.NonDAC"
    )


def test_nondac_group_holds_donors_outside_the_committee(lite_resolver) -> None:
    """The Non-DAC group and the DAC group have no country in common."""
    others = lite_resolver.group("Non-DAC countries", as_of="2026-12-24")
    members = set(others.countries())
    # The 23rd member is the line "Other countries".
    assert (len(others.members()), len(members)) == (23, 22)
    assert {"country/ARE", "country/SAU", "country/TUR"} <= members
    assert members.isdisjoint(lite_resolver.group("DAC").countries())
