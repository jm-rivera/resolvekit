"""Regression checks against the distributed country and UN snapshots."""

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing
from typing import Any

import pytest

from resolvekit import Resolver
from resolvekit._core.model import ResolutionContext
from resolvekit._core.model.entity import EntityRecord
from scripts.data_maintenance.build_optional_phrases import BuildConfig, build


@pytest.fixture(scope="module")
def geo() -> Iterator[Resolver]:
    with Resolver.from_modules(
        module_ids=[
            "geo.countries",
            "geo.continents",
            "geo.regions",
            "geo.continental_unions",
        ]
    ) as resolver:
        yield resolver


def test_countries_have_their_current_names(geo: Resolver) -> None:
    current = {
        "Congo [DRC]": "Democratic Republic of the Congo",
        "Congo [Republic]": "Republic of the Congo",
        "Cape Verde": "Cabo Verde",
        "Czech Republic": "Czechia",
        "Macedonia [FYROM]": "North Macedonia",
        "East Timor": "Timor-Leste",
        "Turkey": "Türkiye",
    }
    assert geo.bulk(list(current), to="name") == list(current.values())


def test_countries_have_the_names_that_tables_use(geo: Resolver) -> None:
    names = {
        "China, mainland": "CHN",
        "China, P.R.: Mainland": "CHN",
        "China, P.R.: Hong Kong": "HKG",
        "China, P.R.: Macao": "MAC",
        "West Bank and Gaza": "PSE",
        "Venezuela (Bol. Rep. of)": "VEN",
        "Bolivia (Plur. State of)": "BOL",
        "TFYR of Macedonia": "MKD",
        "Republik Dominika": "DOM",
        "Republic of Dominica": "DMA",
        "República Árabe Siria": "SYR",
        "Br. Virgin Isds": "VGB",
        "Falkland Isds (Malvinas)": "FLK",
        "Fr. South Antarctic Terr.": "ATF",
        "Myanmar/Burma": "MMR",
        "Puerto Rico (US)": "PRI",
        "Somalia, Fed. Rep.": "SOM",
        "occupied Palestinian territory, including east Jerusalem": "PSE",
        "Antigua": "ATG",
        "RCA": "CAF",
        "السعودية": "SAU",
        "ЮАР": "ZAF",
        "刚果(金)": "COD",
        "Irão": "IRN",
    }
    assert geo.bulk(list(names), to="iso3") == list(names.values())


def test_the_name_in_a_language_is_the_usual_one(geo: Resolver) -> None:
    for language, names in {
        "es": {"Mexico": "México", "Taiwan": "Taiwán", "Hong Kong": "Hong Kong"},
        "fr": {"Turkey": "Turquie", "Western Sahara": "Sahara occidental"},
        "de": {"Zambia": "Sambia", "Germany": "Deutschland"},
        "ru": {"South Africa": "Южно-Африканская Республика"},
        "en": {"Turkey": "Türkiye"},
    }.items():
        assert geo.bulk(list(names), to=f"name:{language}") == list(names.values())
    assert "México" in geo.entity("Mexico").aliases


def test_a_region_keeps_its_name_from_a_country(geo: Resolver) -> None:
    assert geo.resolve_id("Central Africa") == "m49/017"


def test_countries_have_their_current_ioc_codes(geo: Resolver) -> None:
    codes = {"Lebanon": "LBN", "Puerto Rico": "PUR", "Taiwan": "TPE"}
    assert geo.bulk(list(codes), to="ioccountrycode") == list(codes.values())


def test_countries_have_their_un_continent(geo: Resolver) -> None:
    continents = {
        "Kenya": "Africa",
        "United States": "Americas",
        "Brazil": "Americas",
        "Türkiye": "Asia",
        "Russia": "Europe",
        "Kosovo": "Europe",
        "New Caledonia": "Oceania",
        "British Antarctic Territory": "Antarctica",
    }
    assert geo.bulk(list(continents), to="continent") == list(continents.values())


def test_current_iso_codes_round_trip(geo: Resolver) -> None:
    pycountry = pytest.importorskip("pycountry")
    for country in pycountry.countries:
        eid = f"country/{country.alpha_3}"
        for system, value in [
            ("iso2", country.alpha_2),
            ("iso3", country.alpha_3),
            ("iso_numeric", country.numeric),
            ("iso_numeric", str(int(country.numeric))),
        ]:
            assert geo.resolve_id(value, from_system=system) == eid, (system, value)


def test_territories_have_geographic_parents(geo: Resolver) -> None:
    expected = {
        "m49/014": "REU IOT",
        "m49/029": "GLP MTQ",
        "m49/053": "CCK CXR NFK HMD",
        "m49/057": "GUM UMI",
        "m49/061": "ASM PCN",
        "m49/154": "FRO",
        "wikidataId/Q18": "GUF FLK SGS",
        "wikidataId/Q49": "GRL",
        "wikidataId/Q51": "ATB ATA",
    }
    for region, codes in expected.items():
        members = {
            e.entity_id
            for e in geo.within(region, entity_type="geo.country")
            if isinstance(e, EntityRecord)
        }
        assert {f"country/{code}" for code in codes.split()} <= members
    # Political ties should not put Pacific territories in Northern America.
    assert set(geo.within("wikidataId/Q49", entity_type="geo.country", to="iso3")) == {
        "BMU",
        "CAN",
        "GRL",
        "SPM",
        "USA",
    }
    assert "GUM" in geo.within("country/USA", entity_type="geo.country", to="iso3")
    assert "GUF" not in geo.within("Europe", entity_type="geo.country", to="iso3")


def test_dated_former_states(geo: Resolver) -> None:
    historic = set(geo.group("UN", as_of="1980-01-01").countries(to="iso3"))
    assert {"CSK", "DDR", "YUG"} <= historic
    assert len(geo.group("UN", as_of="2026-12-01").members()) == 193
    for code, region, end in [
        ("DDR", "m49/151", "1990-10-03"),
        ("CSK", "m49/151", "1993-01-01"),
        ("YUG", "m49/039", "1992-04-27"),
        ("SUN", "m49/151", "1991-12-26"),
        ("YMD", "m49/145", "1990-05-22"),
    ]:
        assert code in geo.within(
            region, entity_type="geo.country", as_of="1980-01-01", to="iso3"
        )
        assert code not in geo.within(
            region, entity_type="geo.country", as_of=end, to="iso3"
        )
        assert code not in geo.group("UN", as_of=end).countries(to="iso3")


@pytest.mark.parametrize(
    ("texts", "entity_id", "before", "last", "after"),
    [
        (
            ["USSR", "Soviet Union", "URSS", "SUN", "undata-geo/G00003240"],
            "country/SUN",
            "1922-12-29",
            "1991-12-25",
            "1991-12-26",
        ),
        (
            ["Serbia and Montenegro", "SCG", "Federal Republic of Yugoslavia"],
            "country/SCG",
            "1992-04-26",
            "2006-06-02",
            "2006-06-03",
        ),
        (
            ["South Yemen", "People's Democratic Republic of Yemen", "YMD"],
            "country/YMD",
            "1967-11-29",
            "1990-05-21",
            "1990-05-22",
        ),
    ],
)
def test_former_states_that_data_commons_lacks(
    geo: Resolver, texts: list[str], entity_id: str, before: str, last: str, after: str
) -> None:
    for text in texts:
        assert geo.resolve_id(text) == entity_id
        assert geo.resolve_id(text, context={"as_of": last}) == entity_id
        for day in (before, after):
            assert geo.resolve_id(text, context={"as_of": day}) is None


@pytest.mark.parametrize(
    ("region", "as_of", "present", "absent"),
    [
        ("Europe", None, {"XKX"}, {"DDR", "CSK", "YUG"}),
        ("Europe", "1980-01-01", {"XKX", "DDR", "CSK", "YUG", "SUN"}, {"SCG"}),
        ("Southern Europe", None, {"XKX", "SRB"}, {"YUG"}),
        ("Southern Europe", "1980-01-01", {"XKX", "YUG"}, set()),
        ("Eastern Europe", None, {"CZE"}, {"DDR", "CSK", "XKX"}),
        ("Eastern Europe", "1980-01-01", {"DDR", "CSK"}, {"YUG", "XKX"}),
        ("Western Europe", "1980-01-01", {"DEU"}, {"DDR"}),
        ("Caribbean", None, {"CUW", "SXM", "BES"}, {"ANT"}),
        ("Caribbean", "2010-10-09", {"ANT"}, set()),
        ("Caribbean", "2010-10-10", {"CUW"}, {"ANT"}),
    ],
)
def test_regions_of_kosovo_and_former_countries(
    geo: Resolver,
    region: str,
    as_of: str | None,
    present: set[str],
    absent: set[str],
) -> None:
    codes = set(geo.within(region, entity_type="geo.country", as_of=as_of, to="iso3"))
    assert present <= codes
    assert not absent & codes


def test_bundled_country_regions_match_the_builder_rules() -> None:
    from scripts.data_maintenance.refresh_country_regions import country_edges
    from scripts.data_maintenance.replay_remote import DATA

    def rows(items: Iterable[dict[str, Any]]) -> set[tuple[str | None, ...]]:
        columns = ("entity_id", "target_id", "valid_from", "valid_until")
        return {tuple(item[c] for c in columns) for item in items}

    database = DATA / "geo" / "countries" / "entities.sqlite"
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        bundled = rows(
            db.execute("SELECT * FROM relations WHERE relation_type = 'contained_in'")
        )
    expected = rows(country_edges(database).relations)
    assert expected <= bundled
    assert {row for row in bundled if str(row[1]).startswith("m49/")} <= expected


def test_bundled_packs_have_no_country_links_to_published_groups() -> None:
    """The catalogue is the only home of which countries belong to a group."""
    from resolvekit.builder.groups import country_links_to_groups
    from scripts.data_maintenance.replay_remote import DATA

    databases = [
        folder / "entities.sqlite"
        for folder in (path.parent for path in DATA.glob("*/*/metadata.json"))
        if json.loads((folder / "metadata.json").read_bytes())["distribution"]
        == "bundled"
    ]
    assert DATA / "geo" / "countries" / "entities.sqlite" in databases
    links = [link for path in databases for link in country_links_to_groups(path)]
    assert links == []


def test_group_snapshots(geo: Resolver) -> None:
    high = set(geo.group("HIC", as_of="2026-12-24").countries(to="iso3"))
    assert len(high) == 86
    assert {"ASM", "FRO", "GRL", "GUM"} <= high
    ldc = geo.group("LDC", as_of="2026-12-24").countries(to="iso3")
    assert len(ldc) == 43
    assert "LAO" not in ldc
    assert {"BGD", "NPL"} <= set(ldc)

    # The six economies that changed income group in fiscal year 2027.
    income = geo.groups(source="World Bank income groups", as_of="2026-12-24")
    assert sum(len(group.countries()) for group in income) == 217
    changed = ["FSM", "JOR", "LKA", "PHL", "VNM", "TGO"]
    assert geo.group_of(
        changed, source="World Bank income groups", as_of="2026-12-24"
    ) == ["Upper middle income"] * 5 + ["Lower middle income"]


def test_un_geography_dimensions(geo: Resolver) -> None:
    for system, dcid, place in [
        ("undata:coo", "undata/COO-G00001060", "country/FRA"),
        ("undata:counterpart", "undata/GEOGRAPHY_COUNTERPART-G00001610", "country/XKS"),
        ("undata:counterpart", "undata/GEOGRAPHY_COUNTERPART-G00100000", "m49/001"),
    ]:
        assert geo.resolve_id(dcid, from_system=system) == place
        assert geo.resolve(dcid, to="dcid") == place
        assert geo.resolve(place, to=system) == dcid
    assert geo.resolve_id("undata/COO-G00001610", from_system="undata:coo") is None


def test_geographic_country_filter_is_a_projection(geo: Resolver) -> None:
    for root in ("Europe", "wikidataId/Q49"):
        countries = {
            e.entity_id
            for e in geo.within(root, entity_type="geo.country")
            if isinstance(e, EntityRecord)
        }
        for types in (None, ["geo.country", "geo.subregion"]):
            assert countries == {
                e.entity_id
                for e in geo.within(root, entity_type=types)
                if isinstance(e, EntityRecord) and e.entity_type == "geo.country"
            }


def test_uppercase_subdivision_uses_geographic_routing() -> None:
    with Resolver.from_modules(
        module_ids=["geo.countries", "org.governments"]
    ) as resolver:
        for query in ("US-GU", "us-gu"):
            assert resolver.resolve(query).entity_id == "country/GUM"
        assert resolver.resolve("US-CA").entity_id != "country/USA"


def test_punctuation_in_legacy_government_aliases() -> None:
    with Resolver.from_modules(
        module_ids=["geo.countries", "org.governments"]
    ) as resolver:
        for spelling in ("Refugés", "Refugiés"):
            result = resolver.resolve(f"Immigration, {spelling} et Citoyenneté Canada")
            assert result.entity_id == "org/oecd:agency:CAN:10"
            assert result.match_tier is not None
            assert result.match_tier.value == "exact_name"


def test_redirect_target_preferred_only_when_present() -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from resolvekit._core.model import GenerationContext, ResolutionContext
    from resolvekit._packs.geo.sources.exact_name import GeoExactNameSource

    old, active = "wikidataId/Q26903248", "wikidataId/Q1291784"
    store = Mock()
    store.get_entity.return_value = SimpleNamespace(
        entity_type="geo.admin2", attributes={}, prominence=None
    )
    ctx = GenerationContext(
        query=SimpleNamespace(
            raw_text="Ahar County", normalized=SimpleNamespace(normalized="ahar county")
        ),
        context=ResolutionContext(),
        store=store,
        trace=Mock(),
        budget=10,
    )
    hits = [old, active]
    store.lookup_name_exact.side_effect = lambda text, name_kinds: (
        hits if "canonical" in name_kinds else []
    )
    source = GeoExactNameSource()
    assert [v.entity_id for v in source.generate(ctx)] == [active]
    ctx.context = ResolutionContext(entity_types=frozenset({"geo.city"}))
    assert [v.entity_id for v in source.generate(ctx)] == [active]
    ctx.context = ResolutionContext(entity_types=frozenset({"geo.admin4"}))
    assert {v.entity_id for v in source.generate(ctx)} == {old, active}
    ctx.context = ResolutionContext(parent_ids=["some_parent"])
    assert {v.entity_id for v in source.generate(ctx)} == {old, active}
    ctx.context = ResolutionContext()
    hits.pop()
    assert [v.entity_id for v in source.generate(ctx)] == [old]


def test_redirect_cannot_reenter_through_fuzzy_sources() -> None:
    from unittest.mock import Mock

    from resolvekit._core.model import Candidate, MatchTier, ResolutionContext
    from resolvekit._packs.geo.constraints.redirects import GeoRedirectConstraint

    constraint = GeoRedirectConstraint()
    retired = Mock(
        entity_id="wikidataId/Q25177379", sources=[Mock(match_tier=MatchTier.FTS)]
    )
    active = Mock(
        entity_id="wikidataId/Q129369", sources=[Mock(match_tier=MatchTier.EXACT_NAME)]
    )
    candidates: list[Candidate] = [retired, active]
    assert constraint.apply(
        Mock(), ResolutionContext(), candidates, Mock(), Mock()
    ) == [active]
    retired.sources = [Mock(match_tier=MatchTier.EXACT_CODE)]
    assert (
        constraint.apply(Mock(), ResolutionContext(), candidates, Mock(), Mock())
        == candidates
    )


@pytest.mark.parametrize(
    ("text", "context", "expected"),
    [
        ("France", {"country": "FR"}, "country/FRA"),
        ("United States", {"country": "US"}, "country/USA"),
        ("Frnace", {"country": "FR"}, "country/FRA"),
        ("Guyana", {"country": "FR"}, None),
        # Parents are outside their own scope.
        ("France", {"parent_ids": ["country/FRA"]}, None),
        ("United States", {"parent_ids": ["country/USA"]}, None),
        ("Guyana", {"parent_ids": ["country/FRA"]}, None),
    ],
)
def test_naming_the_scope_itself_does_not_resolve_to_one_of_its_parts(
    text, context, expected
):
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        result = resolver.resolve(text, context=context)
        assert result.entity_id == expected


def test_scoped_code_is_not_reassigned_to_another_country(geo: Resolver) -> None:
    """No code system, spelling or full-text match may take over a known code."""
    scopes = {
        "asia": "wikidataId/Q48",
        "europe": "wikidataId/Q46",
        "africa": "wikidataId/Q15",
        "oceania": "wikidataId/Q55643",
        "north america": "wikidataId/Q49",
        "south america": "wikidataId/Q18",
        "americas": "undata-geo/G00134000",
    }
    countries = geo._runner.store_for_domain("geo").list_entities_by_type("geo.country")
    reassigned = set()
    for system in ("iso2", "iso3"):
        owners: dict[str, set[str]] = {}
        for country in countries:
            for code in country.codes:
                if code.system == system:
                    owners.setdefault(code.value.upper(), set()).add(country.entity_id)
        assert len(owners) > 240
        for code, ids in owners.items():
            for name, parent in scopes.items():
                result = geo.resolve(
                    code, context=ResolutionContext(parent_ids=[parent])
                )
                if result.entity_id is not None and result.entity_id not in ids:
                    reassigned.add((code, name, result.entity_id))
    # ANT, the former Netherlands Antilles, is also an exact alias of Antigua.
    assert reassigned == {("ANT", "americas", "country/ATG")}


def test_optional_phrases_match_the_country_names(geo: Resolver) -> None:
    config = BuildConfig()
    shipped = json.loads(config.output.read_text(encoding="utf-8"))
    assert build(store=geo._runner.store_for_domain("geo"), config=config) == shipped, (
        "rerun scripts/data_maintenance/build_optional_phrases.py"
    )
