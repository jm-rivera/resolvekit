"""Tests for Resolver.parse() and the module-level rk.parse() wrapper.

Uses the ``parse_geo_resolver`` fixture (Kenya, Somalia, USA, GBR) to verify
that parse() works on a normally-constructed resolver.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest

from resolvekit._core.api.resolver import Resolver


def test_parse_happy_path(parse_geo_resolver: Resolver) -> None:
    """parse() detects Kenya and Somalia with correct raw-input offsets."""
    text = "drought in northern Kenya and parts of Somalia"
    result = parse_geo_resolver.parse(text)

    surfaces = {e.surface for e in result}
    assert "Kenya" in surfaces, f"Expected 'Kenya' in surfaces, got: {surfaces}"
    assert "Somalia" in surfaces, f"Expected 'Somalia' in surfaces, got: {surfaces}"

    for e in result:
        # Offsets index the raw input
        assert text[e.start : e.end] == e.surface, (
            f"offset mismatch: text[{e.start}:{e.end}]={text[e.start : e.end]!r} "
            f"!= surface={e.surface!r}"
        )
        assert e.score is not None, "resolved entity must have a score float"
        assert isinstance(e.score, float), "score must be float"

    starts = [e.start for e in result]
    assert starts == sorted(starts), f"entities not sorted by start: {starts}"


def test_parse_entity_ids_are_set(parse_geo_resolver: Resolver) -> None:
    text = "Kenya and Somalia"
    result = parse_geo_resolver.parse(text)

    entity_ids = {e.entity_id for e in result}
    assert "country/KEN" in entity_ids, f"Expected country/KEN in {entity_ids}"
    assert "country/SOM" in entity_ids, f"Expected country/SOM in {entity_ids}"


def test_parse_include_nil_false_default(parse_geo_resolver: Resolver) -> None:
    result = parse_geo_resolver.parse("xyz_no_match_999")
    assert all(e.entity_id is not None for e in result.entities), (
        "expected no NIL (entity_id=None) in default result"
    )


def test_parse_include_nil_surfaces_no_match(parse_geo_resolver: Resolver) -> None:
    """include_nil=True returns no fewer entities than the default."""
    text = "Kenya and Somalia"
    result_nil = parse_geo_resolver.parse(text, include_nil=True)
    result_def = parse_geo_resolver.parse(text, include_nil=False)

    assert len(result_nil) >= len(result_def)


def test_parse_dropped_spans_always_present(parse_geo_resolver: Resolver) -> None:
    result = parse_geo_resolver.parse("Kenya")
    assert isinstance(result.dropped_spans, list)


def test_parse_to_pivot_sets_output(parse_geo_resolver: Resolver) -> None:
    text = "Kenya and Somalia"
    result = parse_geo_resolver.parse(text, to="iso3")

    for e in result:
        if e.entity_id == "country/KEN":
            assert e.output == "KEN", f"Expected KEN, got {e.output!r}"
        elif e.entity_id == "country/SOM":
            assert e.output == "SOM", f"Expected SOM, got {e.output!r}"


def test_parse_nil_output_is_none(parse_geo_resolver: Resolver) -> None:
    text = "Kenya"
    result = parse_geo_resolver.parse(text, to="iso3", include_nil=True)
    for e in result:
        if e.entity_id is None:
            assert e.output is None, f"NIL span output should be None, got {e.output!r}"


def test_parse_explain_survives_pivot_replace(parse_geo_resolver: Resolver) -> None:
    """explain() still works after to=.

    dataclasses.replace keeps the same ResolutionResult object.
    """
    text = "Kenya"
    result = parse_geo_resolver.parse(text, to="iso3")
    for e in result:
        if e.entity_id is not None:
            scorecard = e.resolution.explain()
            assert scorecard is not None, "explain() should return a Scorecard"


def test_parse_to_dataframe_has_to_column(parse_geo_resolver: Resolver) -> None:
    pytest.importorskip("pandas")
    text = "Kenya and Somalia"
    result = parse_geo_resolver.parse(text, to="iso3")
    df = result.to_dataframe()
    assert "to" in df.columns, f"Expected 'to' column, got: {df.columns.tolist()}"


def test_module_level_parse_attribute_accessible() -> None:
    import resolvekit as rk

    assert callable(rk.parse), "rk.parse must be callable"
    assert callable(rk.parse_bulk), "rk.parse_bulk must be callable"


def test_module_level_parse_returns_parse_result(
    parse_geo_resolver: Resolver, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Module-level rk.parse() wraps the default resolver's parse().

    The default resolver is patched, so the bundled geo build is not needed.
    """
    import resolvekit as rk
    import resolvekit._convenience as _cv

    monkeypatch.setattr(_cv, "_default", parse_geo_resolver)
    result = rk.parse("Kenya and Somalia")
    surfaces = {e.surface for e in result}
    assert "Kenya" in surfaces


def test_parse_domain_pinning_restricts_to_pack(
    parse_geo_resolver: Resolver,
) -> None:
    """The fixture has only geo, so this checks that domain= is accepted."""
    text = "Kenya and Somalia"
    result = parse_geo_resolver.parse(text, domain="geo")
    for e in result:
        assert e.pack_id == "geo", f"Expected pack_id='geo', got {e.pack_id!r}"


def test_parse_closed_resolver_raises(parse_geo_datapack: Any) -> None:

    r = Resolver.from_datapacks(datapack_paths=[parse_geo_datapack])
    r.close()
    with pytest.raises(RuntimeError, match="closed"):
        r.parse("Kenya")


def test_parse_offsets_correct_after_casefold_expansion_token(
    parse_geo_resolver: Resolver,
) -> None:
    """Offsets stay exact after a token with ß.

    Casefold turns ß into ss, so the normalized text is longer than raw.
    """
    text = "Weiß lives in Kenya"
    result = parse_geo_resolver.parse(text)

    kenya_entities = [e for e in result if e.surface == "Kenya"]
    assert kenya_entities, (
        f"Expected 'Kenya' in parse result; got {[e.surface for e in result]}"
    )

    for e in kenya_entities:
        recovered = text[e.start : e.end]
        assert recovered == e.surface, (
            f"Offset mismatch after Weiß: text[{e.start}:{e.end}]={recovered!r} "
            f"!= surface={e.surface!r}"
        )
    kenya_hit = kenya_entities[0]
    assert kenya_hit.start > text.index("Weiß"), (
        "Kenya entity must start after the Weiß token"
    )


def test_parse_finds_whole_names_of_institutions() -> None:

    text = (
        "The European Union funds the African Development Bank (AfDB)"
        " and the\nCaribbean Community, with the"
        " U.S. Department of Agriculture (USDA) and the"
        " United States Environmental Protection Agency (EPA)."
    )
    with Resolver.auto(warm=False) as resolver:
        found = [(e.surface, e.entity_id) for e in resolver.parse(text)]
    assert found == [
        ("European Union", "EuropeanUnion"),
        ("African Development Bank (AfDB)", "org/oecd:provider:913"),
        ("Caribbean Community", "undata-geo/G00500130"),
        ("U.S. Department of Agriculture (USDA)", "org/oecd:agency:USA:2"),
        (
            "United States Environmental Protection Agency (EPA)",
            "org/oecd:agency:USA:32",
        ),
    ]


@pytest.fixture(scope="module")
def bundled() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as resolver:
        yield resolver


_N_KOREA = {"N Korea": "PRK"}
_DR_CONGO = "Democratic Republic of the Congo"
_MALI = {"Mali": "MLI"}
_U_S_AND_NORTH_KOREA = {"U.S.": "USA", "N. Korea": "PRK", "S. Sudan": "SSD"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("N. Korea and N.Korea", {"N. Korea": "PRK", "N.Korea": "PRK"}),
        ("S Korea, N Korea", {"S Korea": "KOR", "N Korea": "PRK"}),
        ("Eq. Guinea, S. Sudan", {"Eq. Guinea": "GNQ", "S. Sudan": "SSD"}),
        ("Equat. Guinea, Am. Samoa", {"Equat. Guinea": "GNQ", "Am. Samoa": "ASM"}),
        ("It opens at 9 am. Samoa won", {"Samoa": "WSM"}),
        ("It opens at 9 AM. Samoa won", {"Samoa": "WSM"}),
        ("Papua N. Guinea quake", {"Papua N. Guinea": "PNG"}),
        (
            "in Guinea Bissau, South-Sudan",
            {"Guinea Bissau": "GNB", "South-Sudan": "SSD"},
        ),
        ("Korea-South Africa talks", {"Korea": "KOR", "South Africa": "ZAF"}),
        ("Czech Rep. Haiti", {"Czech Rep.": "CZE", "Haiti": "HTI"}),
        ("EE.UU. y S. Africa", {"EE.UU.": "USA", "S. Africa": "ZAF"}),
        ("U.S. Jordan, N. Nigeria, N Nigeria", {"U.S.": "USA", "Jordan": "JOR"}),
        ("Rep. Moldova, the Fed. China", {"Rep. Moldova": "MDA", "China": "CHN"}),
        ("N KOREA, KENYA'S SUDAN", {"N KOREA": "PRK", "KENYA": "KEN", "SUDAN": "SDN"}),
        ("BRASIL E CHINA", {"BRASIL": "BRA", "CHINA": "CHN"}),
        ("U.S.-N. Korea, \u2018S. Sudan\u2019", _U_S_AND_NORTH_KOREA),
        ("N.\nKorea, Japan-N Korea", {"N.\nKorea": "PRK", "Japan": "JPN", **_N_KOREA}),
        (
            "Korea, Dem. Rep. or Dem. Rep. Korea",
            {"Korea, Dem. Rep.": "PRK", "Dem. Rep. Korea": "PRK"},
        ),
        ("Korea (Dem. Rep. of)", {"Korea (Dem. Rep. of)": "PRK"}),
        # The comma separates two countries.
        (
            "Mali, Korea, Democratic Republic of the Congo",
            {**_MALI, "Korea": "KOR", _DR_CONGO: "COD"},
        ),
        (
            "Kenya, Korea, Dem. Rep. of Congo, Mali",
            {"Kenya": "KEN", "Korea": "KOR", "Dem. Rep. of Congo": "COD", **_MALI},
        ),
        # A line end after the name separates it from the next country.
        (
            "Congo, Dem. Rep.\r\nCongo, Rep.\r\nMali",
            {"Congo, Dem. Rep.": "COD", "Congo, Rep.": "COG", **_MALI},
        ),
        (
            "Korea, Dem. People's Rep.\nKorea, Rep.\nMali",
            {"Korea, Dem. People's Rep.": "PRK", "Korea, Rep.": "KOR", **_MALI},
        ),
        (
            "Korea, Dem. People's Rep. of\r\nKorea, Rep. of\r\nMali",
            {"Korea, Dem. People's Rep. of": "PRK", "Korea, Rep. of": "KOR", **_MALI},
        ),
        ("Yemen, Dem. Rep.\nMali", _MALI),
        (
            "Lao People's Dem. Rep.\nMali",
            {"Lao People's Dem. Rep.": "LAO", **_MALI},
        ),
        ("Colombia\nLao Dem. Rep.\nMali", {"Colombia": "COL", "Lao": "LAO", **_MALI}),
        # The line ends inside the name.
        (
            "Mali, China, Dem. Rep. of the\nCongo",
            {**_MALI, "China": "CHN", "Dem. Rep. of the\nCongo": "COD"},
        ),
        (
            "China, Republic of\nColombia",
            {"China, Republic of": "TWN", "Colombia": "COL"},
        ),
        (
            "China, Republic of    Colombia",
            {"China, Republic of": "TWN", "Colombia": "COL"},
        ),
        ("China, Dem. Rep. Korea", {"China": "CHN", "Dem. Rep. Korea": "PRK"}),
        ("the U. S. Korea policy", {"Korea": "KOR"}),
        ("M. Peru\nin N. Kenya", {"Peru": "PER"}),
        ("\u0131s. Kenya", {"Kenya": "KEN"}),
        ("泰国语言、中国语境", {"泰国": "THA", "中国": "CHN"}),
        ("中国语、法国语、英国英语、印度尼西亚语、意大利語、ビルマ語", {}),
        ("美国语带威胁、中国语录", {"美国": "USA", "中国": "CHN"}),
        ("日本語音声、日本語出来る、意大利语文学", {}),
        ("Guinea-Bis., Mali", _MALI),
        # In capitals, "BIS" is the Bank for International Settlements.
        ("GUINEA-BIS., Mali", _MALI),
        ("Guinee-Bis., Mali", _MALI),
        ("the Bosnia-Herz. border", {"Bosnia": "BIH"}),
        ("China-Mali.", {"China": "CHN", "Mali": "MLI"}),
        ("D. Peru\nE. Egypt", {"Peru": "PER", "Egypt": "EGY"}),
        ("in Bang\u00adladesh", {"Bang\u00adladesh": "BGD"}),
        ("\uff2a\uff41\uff50\uff41\uff4e", {"\uff2a\uff41\uff50\uff41\uff4e": "JPN"}),
        ("Mali\u00adbu", {}),
        # A hyphen at the end of a line is part of the name, or layout added it.
        ("exports of Niger-\nia", {"Niger-\nia": "NGA"}),
        ("in Niger\u00ad\r\n ia", {"Niger\u00ad\r\n ia": "NGA"}),
        ("in Guinea-\nBissau", {"Guinea-\nBissau": "GNB"}),
        ("in South-\nSudan", {"South-\nSudan": "SSD"}),
        ("the Domini-\ncan Republic", {"the Domini-\ncan Republic": "DOM"}),
        ("the Kenya-\nUganda line", {"Kenya": "KEN", "Uganda": "UGA"}),
        ("in Mali\u2014\nthe country", _MALI),
        ("grade A-\nU.S. exports", {"U.S.": "USA"}),
        # The letters of a currency sign name no country.
        ("$US.example.org/Kenya", {}),
        ("TZ US$ 40", {"TZ": "TZA"}),
        ("Mali got US$3 billion, U.S.$ 5 or $US 5", _MALI),
        ("the US, $3bn", {"the US": "USA"}),
        ("high income families", {}),
        ("That is how it is.", {}),
        ("日本語とフランス語、越南语、大日本印刷", {}),
        ("دول المغرب العربي, イギリス連邦", {}),
    ],
)
def test_the_longer_form_of_a_name_wins(
    bundled: Resolver, text: str, expected: dict[str, str]
) -> None:
    result = bundled.parse(text)
    assert {m.surface: m.entity_id for m in result} == {
        surface: f"country/{code}" for surface, code in expected.items()
    }
    assert all(text[m.start : m.end] == m.surface for m in result)
    assert not any(m.is_spelling_correction for m in result)


@pytest.mark.parametrize(
    ("text", "surface", "entity_id"),
    [
        ("La crescita in America Latina", "America Latina", "m49/419"),
        ("les pays d'Afrique occidentale", "Afrique occidentale", "m49/011"),
        ("加勒比海地区", "加勒比海", "m49/029"),
    ],
)
def test_regions_link_in_other_languages(
    bundled: Resolver, text: str, surface: str, entity_id: str
) -> None:
    [mention] = bundled.parse(text)
    assert (mention.surface, mention.entity_id) == (surface, entity_id)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # An accent as a character of its own.
        (
            "le Secre\u0301tariat des Nations Unies",
            {"Secre\u0301tariat des Nations Unies": "org/oecd:provider:1036"},
        ),
        ("en Guine\u0301e-\nBissau", {"Guine\u0301e-\nBissau": "country/GNB"}),
        # Joined letters.
        ("ﺍﻟﺼﻴﻦ", "country/CHN"),
        (
            "\u0627\u0644\u0648\ufefb\u064a\u0627\u062a \u0627\u0644\u0645\u062a\u062d\u062f\u0629",
            "country/USA",
        ),
        # Arabic without hamza, with another one, and with vowel marks.
        ("اسبانيا", "country/ESP"),
        ("أسبانيا", "country/ESP"),
        ("الصّين", "country/CHN"),
        ("في الصينِ", {"الصينِ": "country/CHN"}),
        # A letter that is written out as two, before an accent.
        ("\u095c, Pe\u0301rou", {"Pe\u0301rou": "country/PER"}),
        # A cup is not Cuba, "insistent" is not Egypt, and Europe is not Aruba.
        ("أشرب كوبًا من الحليب", {}),
        ("زيري مصرّ على موقفه", {}),
        ("اروبا", {}),
    ],
)
def test_a_name_is_found_in_other_characters(
    bundled: Resolver, text: str, expected: dict[str, str] | str
) -> None:
    result = bundled.parse(text)
    names = {text: expected} if isinstance(expected, str) else expected
    assert {m.surface: m.entity_id for m in result} == names
    assert all(text[m.start : m.end] == m.surface for m in result)


def test_one_arabic_word_with_other_letters_is_only_a_country() -> None:
    """ "For" is no way to write the name of a town."""
    rows = [{"name": "اجل"}, {"name": "الشارع"}, {"name": "مدينة الأمل"}]
    with Resolver.from_records(rows, name="name", domain="geo", warm=False) as own:
        found = own.parse("من أجل الشّارع في مدينه الامل")
    assert [m.surface for m in found] == ["مدينه الامل"]


@pytest.mark.parametrize(
    ("name", "entity_id"),
    [
        ("League of Arab States", "undata-geo/G00500050"),
        ("Cooperation Council for the Arab States of the Gulf", "undata-geo/G00500180"),
        ("Common Market for Eastern and Southern Africa", "undata-geo/G00500159"),
        ("Arab Maghreb Union", "undata-geo/G00500060"),
    ],
)
def test_a_name_is_found_without_the_acronym_it_is_stored_with(
    bundled: Resolver, name: str, entity_id: str
) -> None:
    found = [(m.surface, m.entity_id) for m in bundled.parse(f"The {name} met.")]
    assert found == [(name, entity_id)]


def test_only_an_acronym_can_be_left_out_of_a_name() -> None:
    rows = [{"name": "Lake Clinic (OH)"}, {"name": "River Health Trust (RHT)"}]
    with Resolver.from_records(rows, name="name", warm=False, cache=False) as own:
        found = own.parse("Lake Clinic and River Health Trust")
        assert [m.surface for m in found] == ["River Health Trust"]


def test_only_a_country_before_the_word_for_language_is_a_language() -> None:
    rows = [{"name": "腾讯"}, {"name": "Aster"}]
    with Resolver.from_records(rows, name="name", warm=False, cache=False) as own:
        assert [m.surface for m in own.parse("腾讯语音助手, 腾讯语, Aster语")] == [
            *("腾讯", "腾讯", "Aster")
        ]


def test_a_name_after_the_hyphen_is_no_part_that_is_cut_short() -> None:
    rows = [{"name": n} for n in ("Kenya", "Uganda", "Kenya-Ugandan Railway")]
    with Resolver.from_records(rows, name="name", warm=False, cache=False) as own:
        assert [m.surface for m in own.parse("Kenya-Uganda.")] == ["Kenya", "Uganda"]
        assert not own.parse("Kenya-Ugan.").entities


def test_an_abbreviation_means_the_same_as_in_resolve() -> None:
    names = ["North Hill", "Northern Hill", "South Hill", "UN-Habitat", "Hill"]
    rows = [{"name": name, "id": name} for name in names]
    for domain in ("custom", "org", "geo"):
        with Resolver.from_records(
            rows, name="name", id="id", domain=domain, warm=False, cache=False
        ) as own:
            found = own.parse(
                "N. Hill, S. Hill, S Hill, W. Hill, UN Habitat, un habitat"
            )
            assert [m.surface for m in found] == [
                *("N. Hill", "S. Hill", "S Hill", "UN Habitat")
            ]
            assert [m.entity_id for m in found] == [
                f"{domain}/{name}"
                for name in ("North Hill", "South Hill", "South Hill", "UN-Habitat")
            ]
            assert found[0].entity_id == own.resolve_id("N. Hill")


@pytest.mark.parametrize("domain", ["org", "geo"])
def test_an_abbreviated_name_that_is_stored_keeps_its_owner(domain: str) -> None:
    rows = [{"name": name} for name in ("N. Hill", "North Hill", "Marsh Island")]
    with Resolver.from_records(
        rows, name="name", domain=domain, warm=False, cache=False
    ) as own:
        found = own.parse("N Hill, N. Hill, North Hill, Marsh Is.")
        assert [m.surface for m in found] == [
            *("N Hill", "N. Hill", "North Hill", "Marsh Is.")
        ]
        hill, stored, north, _ = [m.entity_id for m in found]
        assert hill == stored != north


def test_the_search_for_names_stops_at_the_deadline(bundled: Resolver) -> None:
    started = time.monotonic()
    assert bundled.parse("Kenya and Peru met. " * 200_000, timeout=0.1).timed_out
    assert time.monotonic() - started < 8


def test_a_form_of_a_region_hides_the_country_in_it(bundled: Resolver) -> None:
    [region] = bundled.parse("N. Ireland votes")
    assert region.surface == "N. Ireland"
    assert region.entity_type == "geo.region"
    scope = {"entity_types": ["geo.country"]}
    assert not bundled.parse("N. Ireland votes", context=scope).entities
    assert not bundled.parse("N. Nigerai votes", correct_spelling=True).entities


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://en.wikipedia.org/wiki/Chad, Peru", ["Peru"]),
        ("www.germany-travel.de press@japan.example.org", []),
        (r"C:\Users\peru\iran.docx /home/kenya/x data/peru/iran-2.csv", []),
        ("example.com/NATO?lang=en kenya.org", []),
        ('<a href="https://x.org/kenya">Kenya</a>', ["Kenya"]),
        ("https://ru.wikipedia.org/wiki/Россия, Peru", ["Peru"]),
        ("https://ar.wikipedia.org/wiki/مصر www.россия.рф/peru", []),
        ("见https://t.co/abc中国总统", ["中国"]),
        ("#japan @peru Kenya/Uganda", ["japan", "peru", "Kenya", "Uganda"]),
        ("U.S.-based. In Kenya.The end", ["U.S.", "Kenya"]),
        ("https://x.org/bangladseh in bangladseh", ["bangladseh"]),
    ],
)
def test_no_name_is_read_in_an_address(
    bundled: Resolver, text: str, expected: list[str]
) -> None:
    found = bundled.parse(text, correct_spelling=True)
    assert [m.surface for m in found] == expected


def test_an_address_that_is_a_stored_name_links() -> None:
    rows = [{"name": "Booking.com"}, {"name": "Booking"}]
    with Resolver.from_records(rows, name="name", warm=False, cache=False) as own:
        found = [
            m.surface for m in own.parse("Booking.com, booking.com/kenya, Booking")
        ]
    assert found == ["Booking.com", "Booking"]
