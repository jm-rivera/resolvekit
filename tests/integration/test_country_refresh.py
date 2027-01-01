"""Regression checks against the distributed country and UN snapshots."""

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing
from datetime import date, timedelta
from typing import Any

import pytest

from resolvekit import Resolver
from resolvekit._core.model import ReasonCode, ResolutionContext
from resolvekit._core.model.entity import EntityRecord
from resolvekit._core.store import sqlite
from resolvekit._core.util.iso_codes import FORMER_ISO3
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


def test_codes_outside_iso_3166(geo: Resolver) -> None:
    kosovo = geo.entity("XK", from_system="iso2")
    assert kosovo is not None
    assert (kosovo.iso2, kosovo.iso3, kosovo.flag) == ("XK", "XKX", "🇽🇰")
    assert geo.resolve("RQ", from_system="fips104", to="iso3") == "PRI"


def test_a_short_name_needs_its_capital(geo: Resolver) -> None:
    """In small letters it can be a word, and with a capital a code typed wrongly."""
    for text in ("lao", "Per", "Ira"):
        assert geo.resolve_id(text) is None


@pytest.mark.parametrize(
    ("text", "surfaces"),
    [
        # "My house is in Istanbul"
        ("Benim evim Istanbulda", []),
        ("Maurícia Silva é médica em Lisboa.", []),
        ("新泽西州州长今天发表讲话。", []),
        ("他住在泽西。", ["泽西"]),
    ],
)
def test_parse_leaves_other_uses_of_country_names(
    geo: Resolver, text: str, surfaces: list[str]
) -> None:
    assert [entity.surface for entity in geo.parse(text)] == surfaces


def test_suggestions_show_no_name_of_a_time_zone_or_code(geo: Resolver) -> None:
    for text in ("ES", "at", "ISO 3166"):
        shown = {one.matched_name for one in geo.suggest(text, top_k=20)}
        assert not [
            name for name in shown if "/" in name or name.startswith(("estr", "ISO"))
        ]


def test_countries_have_the_names_that_tables_use(geo: Resolver) -> None:
    names = {
        "China, mainland": "CHN",
        "China, P.R.: Mainland": "CHN",
        "China, P.R.: Hong Kong": "HKG",
        "China, P.R.: Macao": "MAC",
        "West Bank and Gaza": "PSE",
        "Venezuela (Bol. Rep. of)": "VEN",
        "Bolivia (Plur. State of)": "BOL",
        "Lao": "LAO",
        "Cook Is": "COK",
        "Falkland Is (Malvinas)": "FLK",
        "Marshall Is": "MHL",
        "Turkiye": "TUR",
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
        "Аландские острова": "ALA",
        "刚果(金)": "COD",
        "Irão": "IRN",
        "Afghanistan, I.R. of": "AFG",
        "Iran, I.R. of": "IRN",
        "St. Vincent & Grens.": "VCT",
        "Venezuela, Rep. Bolivariana de": "VEN",
        "Sahrawi Arab Democratic Republic": "ESH",
        "Occupied Palestinian Territories": "PSE",
        "Territoires palestiniens occupés": "PSE",
        "Kosovo (UNSCR 1244)": "XKX",
        "Kosovo (under UNSC res. 1244)": "XKX",
        "Kosovo (in accordance with UN Security Council resolution 1244 (1999))": "XKX",
        "São Marinho": "SMR",
        "Sao Marinho": "SMR",
        "Barém": "BHR",
        "Ilhas dos Cocos (Keeling)": "CCK",
        "Ilha do Natal": "CXR",
        "Ilhas Falkland": "FLK",
        "Ilhas Caimão": "CYM",
        "Listenstaine": "LIE",
        "Territórios palestinianos": "PSE",
        "São Martinho (Sint Maarten)": "SXM",
        "Territórios Austrais Franceses": "ATF",
        "Toquelau": "TKL",
        "Turquemenistão": "TKM",
        "Ilhas Menores Afastadas dos EUA": "UMI",
        "Ilhas Virgens dos EUA": "VIR",
        "Maiote": "MYT",
        "D.R. of the Congo": "COD",
        "U.R. of Tanzania: Mainland": "TZA",
        "Sudan (Former)": "SDN",
        "Former USSR": "SUN",
        "Fmr Yugoslavia": "YUG",
        "German Federal Republic": "DEU",
        "Yemen Arab Republic": "YEM",
        "North Yemen": "YEM",
        "Yemen People's Republic": "YMD",
        "the New Hebrides": "VUT",
        "Eire": "IRL",
        "Großbritannien": "GBR",
        "Grossbritannien": "GBR",
        "Grande-Bretagne": "GBR",
        "Gran Bretaña": "GBR",
        "Молдавия": "MDA",
        "Jugoslawien": "YUG",
        "中华人民共和国": "CHN",
        "المملكة المغربية": "MAR",
        "تايلند": "THA",
        "جمهورية الكونغو": "COG",
        "جمهورية الكونغو الديمقراطية": "COD",
        "Royaume des Pays-Bas": "NLD",
        "República Popular Democrática de Corea": "PRK",
        "Объединённая Республика Танзания": "TZA",
        "大韩民国": "KOR",
        "VR China": "CHN",
        "BR Deutschland": "DEU",
        "RD do Congo": "COD",
        "Democratic Republic Congo": "COD",
        "Dem. Rep. Congo": "COD",
        "Democratic People's Republic of Korea": "PRK",
        "Democratic Republic of Korea": "PRK",
        "Democratic Republic Korea": "PRK",
        "Dem. Rep. Korea": "PRK",
        "Korea, Democratic Republic": "PRK",
        "Korea, Dem. Rep.": "PRK",
    }
    assert geo.bulk(list(names), to="iso3") == list(names.values())
    assert not geo.resolve("Turkiye").is_spelling_correction
    for text in list(names)[-8:]:
        (found,) = geo.parse(f"Exports of {text} rose.").entities
        assert (found.surface, found.entity_id) == (text, f"country/{names[text]}")


def test_formal_and_former_names_match_only_as_a_whole(geo: Resolver) -> None:
    # The words of "Республика Ирландия" would outweigh the name in another case.
    others = {
        "Ирландии": "country/IRL",
        "Великобритании": "country/GBR",
        "Нидерландов": "country/NLD",
        "Доминики": "country/DMA",
        "argelina": "country/DZA",
        # One wrong letter in a name of several words
        "Royaume des Pays-Bss": "country/NLD",
        "Korolevstvo Norvegia": None,
        "Королевство Норвегии": "country/NOR",
        "Alto Volt": "country/BFA",
        # Typed without its hyphens or its accents
        "Haute Volta": "country/BFA",
        "Nouvelles Hébrides": "country/VUT",
        "République de Trinité et Tobago": "country/TTO",
        "République démocratique de Sao Tomé et Principe": "country/STP",
        "جمهورية ايران الاسلامية": "country/IRN",
        # Part of "Yemen del Norte", of a formal name, and a name of Taiwan
        "del Yemen": None,
        "República Democrática": None,
        "جمهورية الصين": None,
        # Ordinary words close to "Birma", "Barém", "Бирма", "Transjordan", "سيشيل",
        # "Vietname" and "المجر"
        **dict.fromkeys(["firma", "birra", "bioma", "harém", "фирма", "биржа"]),
        **dict.fromkeys(["transforman", "ميشيل", "عمران", "Vietnamese", "الفجر"]),
        # A former state in what is Italy today
        **dict.fromkeys(["Papal State", "Papal States"]),
        # A city in Australia today
        "Gold Coast": None,
        "Gold Coast Colony": "country/GHA",
        "Tanganyika": "country/TZA",
        "Perse": "country/IRN",
        # Formal names in German, Italian, Japanese and Portuguese, and Swahili names
        "Republik Österreich": "country/AUT",
        "Repubblica Italiana": "country/ITA",
        "中華人民共和国": "country/CHN",
        "República Federativa do Brasil": "country/BRA",
        "Uhindi": "country/IND",
        # The usual way to write Oman, without its "sultanate"
        "عمان": "country/OMN",
        # Traditional Chinese, as in Taiwan and in Hong Kong
        **dict.fromkeys(["義大利", "意大利"], "country/ITA"),
        "中國": "country/CHN",
    }
    assert {text: geo.resolve_id(text) for text in others} == others


@pytest.mark.parametrize(
    ("typed", "first"),
    [
        ("исл", ["ISL"]),
        ("боли", ["BOL"]),
        ("阿拉", ["ARE"]),
        ("brit", ["GBR", "VGB"]),
        # Close to a word of "Emiratos Árabes Unidos", and of no whole name
        ("emir", ["ARE"]),
        # The whole name
        ("british guiana", ["GUY"]),
        ("birma", ["MMR"]),
        # Typed with another apostrophe, without accents or without hyphens
        ("république d\N{RIGHT SINGLE QUOTATION MARK}angola", ["AGO"]),
        ("republica del camerun", ["CMR"]),
        ("royaume des pays bas", ["NLD"]),
    ],
)
def test_suggest_needs_the_whole_of_a_formal_or_former_name(
    geo: Resolver, monkeypatch: pytest.MonkeyPatch, typed: str, first: list[str]
) -> None:
    for _ in range(2):
        found = geo.suggest(typed, entity_type="geo.country", top_k=len(first))
        assert [item.entity_id for item in found] == [f"country/{c}" for c in first]
        # A query with many matches reads all the names of an entity.
        monkeypatch.setattr(sqlite, "_SUGGEST_MATCH_JOIN_MAX", 1)


@pytest.mark.parametrize(
    ("day", "entity_id"),
    [
        ("1992-04-26", "country/YUG"),
        ("1992-04-27", "country/SCG"),
        ("2006-06-02", "country/SCG"),
        ("2006-06-03", None),
    ],
)
def test_yugoslavia_means_its_successor_from_1992(
    geo: Resolver, day: str, entity_id: str | None
) -> None:
    for text in ("Yugoslavia", "Jugoslawien", "Югославия", "南斯拉夫"):
        assert geo.resolve_id(text, context={"as_of": day}) == entity_id
    result = geo.resolve("Yugoslavia (country)", context={"as_of": day})
    assert result.entity_id == entity_id
    if entity_id is None:
        assert result.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)
    found = geo.parse("Exports of Yugoslavia rose.", context={"as_of": day}).entities
    assert [entity.entity_id for entity in found] == ([entity_id] if entity_id else [])
    # These names are of the state that ended.
    former = "country/YUG" if entity_id == "country/YUG" else None
    for text in ("Former Yugoslavia", "SFR Yugoslavia", "Fmr Yugoslavia"):
        assert geo.resolve_id(text, context={"as_of": day}) == former


def test_a_fips_code_is_no_name(geo: Resolver) -> None:
    assert geo.resolve_id("CE") is None
    assert geo.resolve_id("CE", from_system="fips104") == "country/LKA"
    assert geo.resolve_id("UK") == "country/GBR"


def test_the_name_in_a_language_is_the_usual_one(geo: Resolver) -> None:
    for language, names in {
        "es": {"Mexico": "México", "Taiwan": "Taiwán", "Hong Kong": "Hong Kong"},
        "fr": {"Turkey": "Turquie", "Western Sahara": "Sahara occidental"},
        "de": {
            "Zambia": "Sambia",
            "Germany": "Deutschland",
            "United Kingdom": "Vereinigtes Königreich",
        },
        "ru": {"South Africa": "Южно-Африканская Республика"},
        "en": {"Turkey": "Türkiye"},
        "zh": {"Italy": "意大利", "United States": "美国"},
        "zh:Hant": {"Italy": "義大利", "United States": "美國", "Hong Kong": "香港"},
    }.items():
        assert geo.bulk(list(names), to=f"name:{language}") == list(names.values())
    assert "México" in geo.entity("Mexico").aliases
    # The simplified name in traditional characters. Taiwan has 南韓 for the country.
    assert geo.resolve_id("韓國") == "country/KOR"


@pytest.mark.parametrize("language", ["en", "de", "es", "fr", "it", "sw"])
def test_the_printed_name_of_saint_martin_is_read_again(
    geo: Resolver, language: str
) -> None:
    printed = geo.resolve("country/MAF", to=f"name:{language}")
    assert geo.resolve_id(printed) == "country/MAF"


def test_regions_have_names_in_the_languages_of_the_countries(geo: Resolver) -> None:
    names = {
        "Afrique occidentale": "m49/011",
        "Westafrika": "m49/011",
        "América Latina": "m49/419",
        "东南亚": "m49/035",
        "東南亞": "m49/035",
        "Europa": "wikidataId/Q46",
        # Names of South Africa, which also name the region
        "Südafrika": "country/ZAF",
        "Afrika Kusini": "country/ZAF",
        # These were corrected to South Africa, Costa Rica and Denmark.
        "南アメリカ": "wikidataId/Q18",
        "Ostafrika": "m49/014",
        "dunia": "m49/001",
        # The names match as a whole
        "occidentale": None,
    }
    assert {name: geo.resolve_id(name) for name in names} == names


def test_a_part_of_a_country_belongs_to_it(geo: Resolver) -> None:
    nations = ["England", "Scotland", "Wales", "Northern Ireland"]
    found = {row.entity_id for row in geo.bulk(nations, context={"country": "GB"})}
    assert None not in found
    assert found <= {
        entity.entity_id
        for entity in geo.within("United Kingdom", entity_type="geo.region")
    }
    assert geo.resolve_id("England", context={"country": "FR"}) is None
    records = [geo.entity(name) for name in nations]
    assert {(one.country_code, one.iso2) for one in records} == {("GB", None)}


def test_a_region_keeps_its_name_from_a_country(geo: Resolver) -> None:
    assert geo.resolve_id("Central Africa") == "m49/017"


def test_countries_have_their_current_ioc_codes(geo: Resolver) -> None:
    codes = {"Lebanon": "LBN", "Puerto Rico": "PUR", "Taiwan": "TPE"}
    assert geo.bulk(list(codes), to="ioccountrycode") == list(codes.values())


def test_an_olympic_code_that_others_use_for_another_place_needs_its_system(
    geo: Resolver,
) -> None:
    for code, country in {"CHI": "country/CHL", "BUR": "country/BFA"}.items():
        assert geo.resolve_id(code) is None
        assert geo.bulk([code]).source[0].entity_id is None
        assert geo.resolve_id(code, from_system="ioccountrycode") == country
        # Capitals do not help, so nothing says so.
        for text in (code, code.lower()):
            [rule] = geo.resolve(text).explain().applied_rules
            assert "ioccountrycode" in rule
    codes = {"GER": "country/DEU", "SUI": "country/CHE", "NED": "country/NLD"}
    assert {code: geo.resolve_id(code) for code in codes} == codes


@pytest.mark.parametrize("country", ["CHL", "KEN"])
@pytest.mark.parametrize(
    ("added", "counts"),
    [
        ({"add_aliases": "own"}, True),
        ({"add_codes": {"ioccountrycode": "own"}}, True),
        ({"add_codes": {"undata": "own"}}, True),
        # The domain geo reads no such code without from_system=.
        ({"add_codes": {"office": "own"}}, False),
    ],
)
def test_the_callers_data_decides_what_such_a_code_means(
    geo: Resolver, country: str, added: dict[str, Any], counts: bool
) -> None:
    rows = [{"iso3": country, "own": "CHI"}]
    with geo.augment(rows, link_on=["iso3"], cache=False, **added) as own:
        assert own.resolve_id("CHI") == (f"country/{country}" if counts else None)


def test_the_withdrawn_codes_are_those_of_iso_3166_3() -> None:
    pycountry = pytest.importorskip("pycountry")
    assert {c.alpha_3 for c in pycountry.historic_countries} == FORMER_ISO3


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
            ("m49", country.numeric),
            ("m49", str(int(country.numeric))),
        ]:
            assert geo.resolve_id(value, from_system=system) == eid, (system, value)


def test_m49_codes_of_regions_and_former_states(geo: Resolver) -> None:
    codes = {
        "World": "001",
        "Africa": "002",
        "South America": "005",
        "Northern America": "021",
        "Europe": "150",
        "Western Europe": "155",
        "USSR": "810",
        "Yugoslavia": "890",
        "Serbia and Montenegro": "891",
    }
    ids = [geo.resolve_id(name) for name in codes]
    assert geo.bulk(list(codes), to="m49") == list(codes.values())
    assert [geo.resolve_id(c, from_system="m49") for c in codes.values()] == ids
    # Without a system, only the numbers of ISO 3166-1 are read.
    assert [geo.resolve_id(c) for c in ("250", "150", "002", "155")] == [
        "country/FRA",
        None,
        None,
        None,
    ]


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

    # The Federal Republic of Yugoslavia kept the code of the state before it.
    for day, entity_id in {
        "1992-04-26": "country/YUG",
        "1998-01-01": "country/SCG",
    }.items():
        context = ResolutionContext(as_of=day)
        assert geo.resolve_id("YUG", from_system="iso3", context=context) == entity_id


@pytest.mark.parametrize(
    ("group", "day", "before", "after"),
    [
        ("UN", "1991-12-24", "SUN", "RUS"),
        ("UN", "2006-06-03", "SCG", "SRB"),
        ("CoE", "2006-06-03", "SCG", "SRB"),
    ],
)
def test_a_successor_takes_the_seat_of_a_former_state(
    geo: Resolver, group: str, day: str, before: str, after: str
) -> None:
    eve = date.fromisoformat(day) - timedelta(days=1)
    earlier = set(geo.group(group, as_of=eve).countries(to="iso3"))
    later = set(geo.group(group, as_of=day).countries(to="iso3"))
    assert earlier - later == {before}
    assert later - earlier == {after}


def test_the_un_has_as_many_members_as_it_states(geo: Resolver) -> None:
    # https://www.un.org/en/about-us/growth-in-un-membership
    totals = {1945: 51, 1950: 60, 1958: 82, 1960: 99, 1961: 104, 1975: 144}
    totals |= {1980: 154, 1990: 159, 1991: 166, 2000: 189, 2004: 191, 2006: 192}
    # The UN counted the seat of Yugoslavia until 2000. Here it ends with the state.
    with_yugoslavia = {1992: 179, 1993: 184, 1994: 185, 1999: 188}
    totals |= {year: total - 1 for year, total in with_yugoslavia.items()}
    assert totals == {
        year: len(geo.group("UN", as_of=f"{year}-12-31").members()) for year in totals
    }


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
        ("World", None, {"XKX", "TWN", "ATA", "BRA"}, {"DDR", "SUN"}),
        ("World", "1980-01-01", {"XKX", "DDR", "SUN", "YMD", "ANT"}, {"SCG"}),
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
