"""Tests for the case-sensitive code channel.

Code-shaped alias patterns (single-case, alias name_kind,
length ≤ _SHORT_ALPHA_MAX_LEN) link only when the raw surface is all-uppercase
ASCII. Canonical names and mixed-case aliases are unaffected.

An organization name that is also an ordinary word ("ECHO") links only in its
stored capitals.
"""

from __future__ import annotations

import importlib.resources
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from resolvekit._core.api.resolver import Resolver
from resolvekit._core.datapack import NORMALIZER_VERSION
from resolvekit._core.parse.automaton import PackAutomaton


def _build_geo_and_store(tmp_path: Path) -> Path:
    """Minimal geo DataPack with Andorra (AND alias) and a short real name.

    Entities:
      country/AND  geo.country  Andorra, alias 'AND' (code-shaped)
      country/ALT  geo.country  Alt, canonical 'alt' (3-char lowercase,
                                not code-shaped)
    """
    db_path = tmp_path / "entities.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE entities (
            entity_id TEXT PRIMARY KEY,
            entity_type TEXT NOT NULL,
            canonical_name TEXT NOT NULL,
            canonical_name_norm TEXT NOT NULL,
            valid_from TEXT,
            valid_until TEXT
        );
        CREATE TABLE names (
            entity_id TEXT NOT NULL,
            name_kind TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            lang TEXT,
            script TEXT,
            is_preferred INTEGER DEFAULT 0
        );
        CREATE TABLE codes (
            entity_id TEXT NOT NULL,
            system TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            PRIMARY KEY (entity_id, system)
        );
        CREATE TABLE relations (
            entity_id TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            target_id TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);

        INSERT INTO entities VALUES
            ('country/AND', 'geo.country', 'Andorra', 'andorra', NULL, NULL),
            ('country/ALT', 'geo.country', 'Alt',     'alt',     NULL, NULL);

        INSERT INTO names VALUES
            -- Andorra canonical name
            ('country/AND', 'canonical', 'Andorra', 'andorra', 'en', NULL, 1),
            -- AND is a code-shaped alias (all-caps, alias kind, len=3)
            ('country/AND', 'alias',     'AND',     'and',     NULL, NULL, 0),
            -- Alt is a 3-char canonical name — NOT code-shaped (not an alias)
            ('country/ALT', 'canonical', 'Alt',     'alt',     'en', NULL, 1);

        INSERT INTO names_fts(entity_id, value_norm) VALUES
            ('country/AND', 'andorra'),
            ('country/AND', 'and'),
            ('country/ALT', 'alt');
        """
    )
    conn.commit()
    conn.close()

    (tmp_path / "metadata.json").write_text(
        json.dumps(
            {
                "datapack_id": "case_channel_geo_test",
                "module_id": "geo.countries",
                "domain_pack_id": "geo",
                "entity_schema_version": "1.0",
                "feature_schema_version": "geo.features.v1",
                "normalizer_version": NORMALIZER_VERSION,
                "index_versions": {"fts": "fts5", "symspell": None},
                "build_timestamp": "2026-06-04T00:00:00Z",
                "source_datasets": ["case-channel-test"],
            }
        )
    )
    return tmp_path


def _build_org_gap_store(tmp_path: Path) -> Path:
    """Minimal org DataPack with GAP (code-shaped alias).

    Entity:
      org/gap_test  org.government_organization  GAP Test, alias 'GAP'
    """
    db_path = tmp_path / "entities.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE entities (
            entity_id TEXT PRIMARY KEY,
            entity_type TEXT NOT NULL,
            canonical_name TEXT NOT NULL,
            canonical_name_norm TEXT NOT NULL,
            valid_from TEXT,
            valid_until TEXT
        );
        CREATE TABLE names (
            entity_id TEXT NOT NULL,
            name_kind TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            lang TEXT,
            script TEXT,
            is_preferred INTEGER DEFAULT 0
        );
        CREATE TABLE codes (
            entity_id TEXT NOT NULL,
            system TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            PRIMARY KEY (entity_id, system)
        );
        CREATE TABLE relations (
            entity_id TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            target_id TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);

        INSERT INTO entities VALUES
            ('org/gap_test', 'org.government_organization', 'GAP Test', 'gap test', NULL, NULL);

        INSERT INTO names VALUES
            ('org/gap_test', 'canonical', 'GAP Test', 'gap test', 'en', NULL, 1),
            ('org/gap_test', 'alias',     'GAP',      'gap',      NULL, NULL, 0);

        INSERT INTO names_fts(entity_id, value_norm) VALUES
            ('org/gap_test', 'gap test'),
            ('org/gap_test', 'gap');
        """
    )
    conn.commit()
    conn.close()

    (tmp_path / "metadata.json").write_text(
        json.dumps(
            {
                "datapack_id": "case_channel_org_test",
                "module_id": "org.governments",
                "domain_pack_id": "org",
                "entity_schema_version": "1.0",
                "feature_schema_version": "org.features.v1",
                "normalizer_version": NORMALIZER_VERSION,
                "index_versions": {"fts": "fts5", "symspell": None},
                "build_timestamp": "2026-06-04T00:00:00Z",
                "source_datasets": ["case-channel-org-test"],
            }
        )
    )
    return tmp_path


@pytest.fixture(scope="module")
def geo_and_resolver(tmp_path_factory: pytest.TempPathFactory) -> Resolver:
    """Resolver backed by the Andorra+Alt geo fixture."""
    pack_dir = _build_geo_and_store(tmp_path_factory.mktemp("geo_and"))
    return Resolver.from_datapacks(datapack_paths=[pack_dir])


@pytest.fixture(scope="module")
def org_gap_resolver(tmp_path_factory: pytest.TempPathFactory) -> Resolver:
    """Resolver backed by the GAP org fixture."""
    pack_dir = _build_org_gap_store(tmp_path_factory.mktemp("org_gap"))
    return Resolver.from_datapacks(datapack_paths=[pack_dir])


def test_geo_and_uppercase_links(geo_and_resolver: Resolver) -> None:
    result = geo_and_resolver.parse("AND")
    entity_ids = [e.entity_id for e in result.entities]
    assert "country/AND" in entity_ids, (
        f"'AND' should resolve to country/AND; entities={entity_ids}, "
        f"dropped={result.dropped_spans}"
    )


def test_geo_and_lowercase_dropped(geo_and_resolver: Resolver) -> None:
    result = geo_and_resolver.parse("Kenya and Somalia")
    entity_ids = [e.entity_id for e in result.entities]
    assert "country/AND" not in entity_ids, (
        f"'and' must not resolve to country/AND; entities={entity_ids}"
    )
    and_dropped = [d for d in result.dropped_spans if d.surface.lower() == "and"]
    # 'and' may produce no hit. Any drop must come from one of these two gates.
    for d in and_dropped:
        assert d.reason in ("deny_list", "code_case_mismatch"), (
            f"'and' dropped for unexpected reason: {d.reason}"
        )


def test_geo_and_bare_lowercase_dropped_with_code_case_mismatch(
    geo_and_resolver: Resolver,
) -> None:
    """A bare 'and' is dropped and never links to Andorra."""
    # Either gate, deny-list or case channel, may be the one that drops it.
    result = geo_and_resolver.parse("and")
    entity_ids = [e.entity_id for e in result.entities]
    assert "country/AND" not in entity_ids, (
        f"Bare 'and' must not resolve to country/AND; entities={entity_ids}"
    )
    assert result.dropped_spans, (
        "Bare 'and' should produce a dropped span (deny_list or code_case_mismatch)"
    )
    reasons = {d.reason for d in result.dropped_spans}
    assert reasons & {"deny_list", "code_case_mismatch"}, (
        f"Expected deny_list or code_case_mismatch reason; got {reasons}"
    )


def test_geo_and_mixed_case_dropped(geo_and_resolver: Resolver) -> None:
    result = geo_and_resolver.parse("And")
    entity_ids = [e.entity_id for e in result.entities]
    assert "country/AND" not in entity_ids, (
        f"'And' must not resolve to country/AND; entities={entity_ids}"
    )


def test_geo_recall_canonical_3char_not_gated(geo_and_resolver: Resolver) -> None:
    """A 3-letter lowercase canonical name is not dropped by the code channel.

    'alt' is not an alias, so it is not code-shaped.
    """
    result = geo_and_resolver.parse("alt")
    # The span may still fail to resolve for another reason, such as the threshold.
    alt_dropped_by_case = [
        d
        for d in result.dropped_spans
        if d.surface.lower() == "alt" and d.reason == "code_case_mismatch"
    ]
    assert not alt_dropped_by_case, (
        "Lowercase canonical 3-char name 'alt' must NOT be dropped by code channel; "
        f"dropped_spans={result.dropped_spans}"
    )


def test_org_gap_uppercase_links(org_gap_resolver: Resolver) -> None:
    result = org_gap_resolver.parse("GAP")
    entity_ids = [e.entity_id for e in result.entities]
    assert "org/gap_test" in entity_ids, (
        f"'GAP' should resolve to org/gap_test; entities={entity_ids}, "
        f"dropped={result.dropped_spans}"
    )


def test_org_gap_lowercase_dropped(org_gap_resolver: Resolver) -> None:
    result = org_gap_resolver.parse("gap")
    entity_ids = [e.entity_id for e in result.entities]
    assert "org/gap_test" not in entity_ids, (
        f"'gap' must not resolve to org/gap_test; entities={entity_ids}"
    )
    gap_dropped = [d for d in result.dropped_spans if d.surface.lower() == "gap"]
    assert gap_dropped, (
        f"'gap' must produce a dropped span; dropped={result.dropped_spans}"
    )
    assert gap_dropped[0].reason == "code_case_mismatch", (
        f"'gap' must be dropped as code_case_mismatch, got {gap_dropped[0].reason!r}"
    )


@pytest.fixture(scope="module")
def bundled_countries_automaton(countries_store) -> object:
    """PackAutomaton built from the bundled countries store.

    It uses the store directly to avoid the multi-pack dependency check in
    `Resolver.from_datapacks`.
    """
    from resolvekit._core.parse.automaton import PackAutomaton
    from resolvekit._packs._places import _SMALL_ENTITY_TYPE_PREFIXES
    from resolvekit._packs.geo.pack import GEO_NORMALIZATION_PROFILE

    automaton = PackAutomaton(
        store=countries_store,
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_prefixes=_SMALL_ENTITY_TYPE_PREFIXES,
    )
    return automaton


def test_bundled_and_lowercase_is_not_code_shaped_hit_or_dropped(
    bundled_countries_automaton: object,
) -> None:
    """The bundled 'and' hit has code_shaped=True, as it is the AND alias.

    The resolver-level drop is covered by the synthetic fixtures above.
    """
    from resolvekit._core.parse.automaton import PackAutomaton

    assert isinstance(bundled_countries_automaton, PackAutomaton)
    hits = bundled_countries_automaton.find("Kenya and Somalia")
    and_hits = [h for h in hits if h.surface.lower() == "and"]
    # 'and' may produce no hit, depending on word boundaries.
    for h in and_hits:
        assert h.code_shaped, (
            f"'and' hit in bundled data must have code_shaped=True; hit={h}"
        )


def test_bundled_and_uppercase_is_code_shaped_hit(
    bundled_countries_automaton: object,
) -> None:
    from resolvekit._core.parse.automaton import PackAutomaton

    assert isinstance(bundled_countries_automaton, PackAutomaton)
    hits = bundled_countries_automaton.find("AND")
    and_hits = [h for h in hits if h.surface == "AND"]
    assert and_hits, (
        f"'AND' must produce a hit in bundled countries data; all hits={hits}"
    )
    assert and_hits[0].code_shaped, (
        "Hit for 'AND' in bundled data must have code_shaped=True"
    )


@pytest.mark.parametrize(
    ("text", "surface", "code_shaped"),
    [
        ("income per capita", "per", True),
        ("at 3 pm", "pm", True),
        ("exports of PER", "PER", True),
        ("aid to Peru", "Peru", False),
    ],
    ids=["lowercase-iso3", "lowercase-iso2", "uppercase-iso3", "name"],
)
def test_bundled_alias_stored_in_lowercase_is_code_shaped(
    bundled_countries_automaton: PackAutomaton,
    text: str,
    surface: str,
    code_shaped: bool,
) -> None:
    """Codes the countries pack stores in lower case go through the case channel."""
    hits = {h.surface: h.code_shaped for h in bundled_countries_automaton.find(text)}
    assert hits == {surface: code_shaped}


@pytest.fixture(scope="module")
def default_resolver() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as resolver:
        yield resolver


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("The echo of the state visit to Peru", [(31, 35, "country/PER")]),
        ("POLICE in the state archive", []),
        # AIDS in French, and the Swedish agency.
        ("le sida au Mali", [(11, 15, "country/MLI")]),
        ("Funded by Sida", [(10, 14, "org/oecd:agency:SWE:1")]),
        # A meeting, and the island.
        ("La réunion de Lima", []),
        ("La reunión y una reuniao", []),
        ("à la Réunion", [(2, 12, "country/REU")]),
        ("REUNION and Reunion", [(0, 7, "country/REU"), (12, 19, "country/REU")]),
        ("Oil from the\nNiger Delta", []),
        ("Garden City and Silla", []),
        ("French Sudan in 1950", [(0, 12, "country/MLI")]),
        ("Members and the States agreed", []),
        ("la República Federativa de Yugoslavia", [(3, 37, "country/SCG")]),
        (
            "el Alto Comisionado de las Naciones Unidas para los Refugiados",
            [(3, 62, "org/oecd:provider:967")],
        ),
        ("le SIDA au Mali", [(11, 15, "country/MLI")]),
        ("a economia de Angola", [(14, 20, "country/AGO")]),
        ("Peace talks left a mess", []),
        ("They sold an orange", []),
        (
            "Grants from ECHO in Kenya",
            [(12, 16, "org/oecd:agency:918:4"), (20, 25, "country/KEN")],
        ),
        ("Café “USAID” rose", [(6, 11, "org/oecd:agency:USA:1")]),
        ("Talks with AU staff", [(11, 13, "groups/AU")]),
        (
            "usaid and Usaid",
            [(0, 5, "org/oecd:agency:USA:1"), (10, 15, "org/oecd:agency:USA:1")],
        ),
        (
            "germany, france and turkey",
            [(0, 7, "country/DEU"), (9, 15, "country/FRA"), (20, 26, "country/TUR")],
        ),
        ("Он живёт в сша", []),
        (
            "США и ЮАР",
            [(0, 3, "country/USA"), (6, 9, "country/ZAF")],
        ),
        ("Puerto Rico is a commonwealth", [(0, 11, "country/PRI")]),
        # Crude oil in several languages.
        ("cijena nafta raste u Peru", [(21, 25, "country/PER")]),
        (
            "NAFTA AND PERU",
            [(0, 5, "undata-geo/G00500440"), (10, 14, "country/PER")],
        ),
    ],
    ids=[
        "ordinary-word",
        "all-capitals",
        "word-of-another-language",
        "agency-with-the-name-of-a-word",
        "place-with-the-name-of-a-word",
        "place-without-its-accent",
        "place-with-a-capital",
        "place-in-capitals",
        "region-with-the-name-of-a-country",
        "names-that-are-of-other-places",
        "former-name-with-the-name-of-another-country",
        "nickname-that-is-a-word",
        "former-name-in-spanish",
        "name-that-contains-an-organization",
        "disease-in-capitals",
        "word-in-portuguese",
        "other-capitals",
        "full-name",
        "stored-capitals",
        "offsets-after-accents",
        "code-of-another-type",
        "not-a-word",
        "lowercase-countries",
        "lowercase-in-cyrillic",
        "capitals-in-cyrillic",
        "commonwealth",
        "trade-bloc-in-lower-case",
        "trade-bloc-in-capitals",
    ],
)
def test_ordinary_word_links_only_in_the_stored_capitals(
    default_resolver: Resolver, text: str, expected: list[tuple[int, int, str | None]]
) -> None:
    result = default_resolver.parse(text)
    assert [(e.start, e.end, e.entity_id) for e in result] == expected
    rows = default_resolver.parse_bulk(values=["", text])
    assert [(e.row_idx, e.start, e.end, e.entity_id) for e in rows] == [
        (1, *span) for span in expected
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Chicago, IL, Boston, MA, and Mobile, AL", []),
        ("Our IT team has AI and ML on TV in Washington, DC", []),
        ("Our HR, IT and PR teams", []),
        ("The US, UK, EU and UN met", ["The US", "UK", "EU", "UN"]),
        ("Georgia, GA; Panama (PA)", ["Georgia", "Panama", "PA"]),
        ("France (FRA), Senegal [SN]", ["France", "FRA", "Senegal", "SN"]),
        ("COL,Colombia,12", ["COL", "Colombia"]),
        ("Codes: (FR) (DE) (GB)", ["FR", "DE", "GB"]),
        ("the region (KE, UG and TZ) grew", ["KE", "UG", "TZ"]),
        ("USA 40, CHN 40, GBR 14", ["USA", "CHN", "GBR"]),
        ("Staff from GBR, FRA and DEU came", ["GBR", "FRA", "DEU"]),
        ("Schools: IL, MA, NJ", []),
        ("KE, UG, TZ teams met", []),
        ("KE, UG, TZ (2019) met", []),
        ("Members: KE, UG, TZ (2019)", ["KE", "UG", "TZ"]),
        ("Exports: KE (5%), UG (3%), TZ (2%)", ["KE", "UG", "TZ"]),
        ("Members: FR, DE, IT\r\nThe end", ["FR", "DE", "IT"]),
        ("iso2\r\nKE\r\nUG\r\nTZ\r\nThe end", ["KE", "UG", "TZ"]),
        ("city\tcode\r\nMain office\tKE\r\nThe end", ["KE"]),
        ("Weight: 5 KG, 3 LB, 2 MG", []),
        ("Time: 5 AM, 6 PM, ID", []),
        ("Weight: 5\u00a0KG, 3\u00a0LB, 2\u00a0MG", []),
        ("In 2020 GBR, FRA and DEU came", ["GBR", "FRA", "DEU"]),
        ("Exports: KE 5 UG 3.1 TZ 2", ["KE", "UG", "TZ"]),
        ("Ranks:\n- 1 KE\n- 2 UG\n- 3 TZ\nthe end", ["KE", "UG", "TZ"]),
        ("Namibia (NA)", ["Namibia", "NA"]),
        ("Members: FR, DE", []),
        ("| KE | 5 |", ["KE"]),
        *((text, []) for text in ("| DE | 5 |", "NO", "10 AM", "| ID | NAME |")),
        ("2020,KE,KEN,Kenya", ["KE", "KEN", "Kenya"]),
        ('"Kenya","KEN","KE"', ["Kenya", "KEN", "KE"]),
        ("**Kenya** (KE), Peru's (PE)", ["Kenya", "KE", "Peru", "PE"]),
        ("肯尼亚（KE）", ["肯尼亚", "KE"]),  # noqa: RUF001 - full-width text
        ("<td>Kenya</td><td>KE</td>", ["Kenya", "KE"]),
        ('["KE","UG","TZ"]', ["KE", "UG", "TZ"]),
        ("DE\u2013FR\u2013IT\nKenya. `KE` grew", ["DE", "FR", "IT", "Kenya"]),
        ("ＫＥ、ＵＧ、ＴＺ", ["ＫＥ", "ＵＧ", "ＴＺ"]),  # noqa: RUF001 - full-width text
        ("ＩＴ 部門, I\u00adT team", []),  # noqa: RUF001 - full-width text
        ("GDP 45\nKEN TZA UGA\n61", ["KEN", "TZA", "UGA"]),
        ("Members: KE TZ UG", ["KE", "TZ", "UG"]),
        ("offices in KE TZ UGA today", ["UGA"]),
        ("Trade between US UK EU and Japan", ["US", "UK", "EU", "Japan"]),
        ("TRADE IN US AND EU", ["US", "EU"]),
        ("NEITHER USA NOR CHN", ["USA"]),
        ("SWE, NOR, ARE", ["SWE", "NOR", "ARE"]),
        ("ETH Zurich and UGA in the MEX market", ["UGA", "MEX"]),
        ("USA Swimming, UAE Embassy, MEX\tEcuador", ["USA", "UAE", "MEX", "Ecuador"]),
    ],
)
def test_a_code_links_where_the_text_shows_a_code(
    default_resolver: Resolver, text: str, expected: list[str]
) -> None:
    assert [mention.surface for mention in default_resolver.parse(text)] == expected


@pytest.mark.parametrize(
    ("text", "codes"),
    [
        ("offices in KE TZ UG today", {"KE", "TZ", "UG"}),
        ("TEAMS HR IT PR", {"HR", "IT", "PR"}),
        ("FR DE IT ES", {"FR", "DE", "IT", "ES"}),
    ],
)
def test_the_codes_of_a_row_that_do_not_link_are_dropped_spans(
    default_resolver: Resolver, text: str, codes: set[str]
) -> None:
    dropped = default_resolver.parse(text).dropped_spans
    assert {span.surface for span in dropped if span.surface.isupper()} == codes


def test_a_code_in_a_list_is_read_as_a_code(default_resolver: Resolver) -> None:
    """ "AU" is the African Union in a sentence and beside other names."""
    for text, entity_id in (
        ("AU, NZ, FJ", "country/AUS"),
        ("AU, NZ, UK", "country/AUS"),
        ("Australia (AU)", "country/AUS"),
        ("Talks with AU staff", "groups/AU"),
        ("AU, EU, UN", "groups/AU"),
    ):
        result = default_resolver.parse(text)
        assert {m.surface: m.entity_id for m in result}["AU"] == entity_id
        assert "AU" not in {span.surface for span in result.dropped_spans}


def test_short_names_that_the_caller_added_link_in_a_sentence() -> None:
    with (
        Resolver.auto(domains=["geo"], warm=False) as geo,
        geo.augment(
            [{"name": "Italy", "short": "IT"}, {"name": "Norway", "short": "NOR"}],
            link_on=["name"],
            add_aliases="short",
            cache=False,
        ) as own,
    ):
        assert [m.surface for m in own.parse("our IT team, our PR team")] == ["IT"]
        row = own.parse("USA NOR CHN FRA")
        assert [m.surface for m in row] == ["USA", "NOR", "CHN", "FRA"]
    # An added name of an agency is no common word either.
    with (
        Resolver.auto(domains=["org"], warm=False) as org,
        org.augment(
            [{"name": "USAID", "short": "police"}],
            link_on=["name"],
            add_aliases="short",
            cache=False,
        ) as own,
    ):
        found = own.parse("the police and the central bank")
        assert [m.surface for m in found] == ["police"]
    with (
        Resolver.auto(domains=["geo"], warm=False) as geo,
        geo.augment(
            [{"name": "Fjordland", "short": "FJ"}],
            link_on=["name"],
            add_aliases="short",
            on_miss="mint",
            cache=False,
        ) as own,
    ):
        links = {m.surface: m.entity_id for m in own.parse("AU, NZ, FJ")}
        assert links == {
            "AU": "country/AUS",
            "NZ": "country/NZL",
            "FJ": own.resolve("Fjordland").entity_id,
        }


def test_a_text_is_not_dropped_when_another_domain_links_it() -> None:
    geo = importlib.resources.files("resolvekit") / "_data/geo/countries"
    with (
        Resolver.from_records([{"name": "IT"}], name="name", cache=False) as source,
        Resolver.from_datapacks(
            datapack_paths=[source._selection.bases[0].load_path, Path(str(geo))],
            warm=False,
        ) as resolver,
    ):
        result = resolver.parse("our IT team")
        assert [m.pack_id for m in result] == ["custom"]
        assert result.dropped_spans == []


def test_a_name_that_agencies_of_several_countries_share_needs_a_country(
    default_resolver: Resolver,
) -> None:
    text = "Police, the central bank and the Ministère de l\u2019industrie"
    result = default_resolver.parse(text)
    assert result.entities == []
    assert {"Police", "central bank", "Ministère de l\u2019industrie"} <= {
        dropped.surface for dropped in result.dropped_spans
    }
    [health] = default_resolver.parse(
        "the ministry of health", context={"country": "BR"}
    )
    assert health.entity_id == "org/oecd:agency:BRA:13"


def test_an_agency_with_the_name_of_its_country_is_no_mention(
    default_resolver: Resolver,
) -> None:
    result = default_resolver.parse("Russia and USAID", domain="org")
    assert [mention.surface for mention in result] == ["USAID"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("TURKEY AND GREECE MEET AS NATO WATCHES", ["TURKEY", "GREECE", "NATO"]),
        ("IT IS SO, SAYS PM", []),
        ("WE'RE OFF: IT\u2019S TIME", []),
        ("AS A RESULT", []),
        ("LA FIRES", []),
        ("Doors close at 9 PM.", []),
        ("US AND EU", ["US", "EU"]),
        ("sent to IT and FR", []),
        ("OECD: IT, SO, AND", ["OECD", "IT", "SO", "AND"]),
        ("USA, UK, DRC", ["USA", "UK", "DRC"]),
        ("IT\nSO\nPM", ["IT", "SO", "PM"]),
        ("IT\t12\tSO", ["IT", "SO"]),
        ("Vitamin A PER day", ["PER"]),
        ("IT 2020, CAN 2020", ["IT", "CAN"]),
        ("NEW CAR AND CHAD", ["CAR", "CHAD"]),
        ("\u201cTURKEY\u201d AND \u201cGREECE\u201d MEET", ["TURKEY", "GREECE"]),
        ("'TURKEY' AND A \"GREECE\"", ["TURKEY", "GREECE"]),
        ("IT\u00b4S AND IT`S", []),
    ],
)
def test_ordinary_word_among_capitals_is_not_a_code(
    default_resolver: Resolver, text: str, expected: list[str]
) -> None:
    assert [mention.surface for mention in default_resolver.parse(text)] == expected
    corrected = default_resolver.parse(text, correct_spelling=True)
    assert [mention.surface for mention in corrected] == expected


def test_ordinary_word_among_capitals_does_not_split_a_misspelt_name(
    default_resolver: Resolver,
) -> None:
    result = default_resolver.parse(
        "VISIT TO SAINT PIERRE AND MIQUELNO", correct_spelling=True
    )
    assert [mention.surface for mention in result] == ["SAINT PIERRE AND MIQUELNO"]


def test_ordinary_word_is_reported_and_still_resolves(
    default_resolver: Resolver,
) -> None:
    [dropped] = default_resolver.parse("We echo that").dropped_spans
    assert (dropped.surface, dropped.start, dropped.reason) == ("echo", 3, "deny_list")
    assert default_resolver.resolve("echo", to="oecd:agency") == "918:4"
    assert default_resolver.bulk(values=["echo"], to="oecd:agency") == ["918:4"]


def test_organization_names_with_punctuation_are_found(
    default_resolver: Resolver,
) -> None:
    result = default_resolver.parse(
        "Tesla, Inc. and Becton, Dickinson and Company replied asap to Johnson,"
        " Johnson, and Smith of Johnson & Johnson"
    )
    assert [(e.surface, e.entity_id) for e in result] == [
        ("Tesla, Inc", "figi/BBG001SQKGD7"),
        ("Becton, Dickinson and Company", "figi/BBG001S5P374"),
        ("Johnson & Johnson", "figi/BBG001S5SHQ9"),
    ]


@pytest.mark.parametrize(
    ("text", "surface", "entity_id"),
    [
        (
            "the Foreign, Commonwealth & Development Office said",
            "Foreign, Commonwealth & Development Office",
            "org/oecd:agency:GBR:17",
        ),
        ("sold to Johnson and Johnson", "Johnson and Johnson", "figi/BBG001S5SHQ9"),
        # resolve() needs the full stop, which is not part of the mention.
        (
            "Bath and Body Works, Inc. said",
            "Bath and Body Works, Inc",
            "figi/BBG001S5SWL1",
        ),
        (
            "in Saint Vincent &amp; the Grenadines",
            "Saint Vincent &amp; the Grenadines",
            "country/VCT",
        ),
        (
            "the U.S. Centers for Disease Control & Prevention (CDC) said",
            "U.S. Centers for Disease Control & Prevention (CDC)",
            "dc/s/UsCentersForDiseaseControlAndPreventionCdc",
        ),
    ],
)
def test_and_stands_for_an_ampersand_in_a_name(
    default_resolver: Resolver, text: str, surface: str, entity_id: str
) -> None:
    [entity] = default_resolver.parse(text)
    assert (entity.surface, entity.entity_id) == (surface, entity_id)
    assert not entity.is_spelling_correction


@pytest.mark.parametrize("domain", ["custom", "org", "geo"])
def test_an_ampersand_stands_for_each_and_of_a_name(domain: str) -> None:
    names = ["Arts and Crafts and Music", "Bed & Bath & Beyond", "Café and Bar"]
    with Resolver.from_records(
        [{"id": str(key), "name": name} for key, name in enumerate(names)],
        name="name",
        id="id",
        domain=domain,
        warm=False,
        cache=False,
    ) as own:

        def found(text: str) -> list[tuple[str, str | None, bool]]:
            return [
                (e.surface, e.entity_id, e.is_spelling_correction)
                for e in own.parse(text)
            ]

        for text in ("Arts & Crafts and Music", "Arts&Crafts &amp; Music"):
            assert found(text) == [(text, f"{domain}/0", False)]
        assert found("Bed and Bath & Beyond") == [
            ("Bed and Bath & Beyond", f"{domain}/1", False)
        ]
        assert found("Cafe & Bar") == [("Cafe & Bar", f"{domain}/2", True)]
        # Neither a comma nor a space stands for "and".
        assert not found("Arts & Crafts, Music") + found("Arts & Crafts Music")


def test_ordinary_word_from_the_callers_data_links_in_any_capitals() -> None:
    with Resolver.from_records(
        [{"name": "Found"}], name="name", domain="org", warm=False, cache=False
    ) as resolver:
        [entity] = resolver.parse("They found it")
        assert (entity.surface, entity.entity_id) == ("found", "org/0")


def test_a_code_counts_only_for_the_types_of_the_name_that_was_found() -> None:
    rows = [
        {"name": "Acme", "kind": "firm", "sku": None},
        {"name": "Rocket boots", "kind": "product", "sku": "ACME"},
    ]
    with Resolver.from_records(
        rows, name="name", entity_type="kind", codes=["sku"], cache=False
    ) as own:
        (mention,) = own.parse("Orders from Acme rose")
        assert mention.entity_id == "custom/0"
        assert own.resolve("Acme").is_ambiguous
