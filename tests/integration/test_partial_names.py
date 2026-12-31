"""Text that is only part of a name does not match."""

from collections.abc import Iterator

import polars as pl
import pytest

from resolvekit import Resolver
from resolvekit.types import ReasonCode, ResolutionStatus
from scripts.benchmark.record_answers import MODULES, ROOT

# Labels that no rule or word list was tuned on. They are not in
# benchmarks/data/no_match.parquet. Three labels of the same list are left out,
# because they are names in the catalogue: "Justice" (ministries of justice),
# "Transition countries" (a UN group) and "Waste management" (Waste Management, Inc.).
HELD_OUT = """
Drinking water; Basic health; Debt service; Government spending; Rural areas;
Economic infrastructure; Social services; Business support; Capital markets;
Construction policy; Consumer protection; Cultural heritage; Data collection;
Digital economy; Drug control; Early childhood; Electric power; Employment creation;
Export promotion; External debt; Financial inclusion; Fishing; Food crops; Forestry;
Gas distribution; Geothermal energy; Health education; Household income;
Human development; Hydropower; Immigration; Industry; Innovation; Insurance;
International trade; Irrigation; Labour rights; Land management; Legal reform;
Livestock; Manufacturing; Media freedom; Mining; Multisector aid; Nutrition;
Ocean health; Policy research; Poverty reduction; Rail transport;
Regional integration; Reproductive health; Science and technology;
Secondary education; Security sector; Southern countries; Telecommunications;
Tuberculosis control
"""


@pytest.fixture(scope="module")
def resolvers() -> Iterator[dict[str, Resolver]]:
    with (
        Resolver.from_modules(module_ids=MODULES["geo"], warm=False) as geo,
        Resolver.from_modules(module_ids=MODULES["org"], warm=False) as org,
        Resolver.from_modules(module_ids=MODULES["both"], warm=False) as both,
    ):
        yield {"geo": geo, "org": org, "both": both}


def test_table_labels_do_not_resolve(resolvers: dict[str, Resolver]) -> None:
    rows = pl.read_parquet(ROOT / "benchmarks" / "data" / "no_match.parquet")
    labels = rows.filter(pl.col("notes") == "table label")["query"].to_list()
    assert labels
    labels += [label.strip() for label in HELD_OUT.split(";")]
    results = {t: resolvers["both"].resolve(t) for t in labels}
    assert {t: r.entity_id for t, r in results.items() if r.is_resolved} == {}


@pytest.mark.parametrize(
    ("domains", "text", "entity_id"),
    [
        ("org", "Aviation", "org/oecd:agency:HRV:29"),
        ("geo", "Developing countries", "groups/UN.LLDC"),
        # Half of the four identifying words, but only two.
        ("org", "Civil aviation", "org/oecd:agency:HRV:29"),
        ("geo", "Total", "DAC/DacMembers"),
        # A company matches on its first words, and these come later in the name.
        ("org", "Manufacturing", "figi/BBG001S6FRV3"),
        # Only a company matches on its first words.
        ("org", "Alaskan", "politicalParty/AlaskanIndependenceParty"),
        ("geo", "African", "groups/AU"),
        # An ordinary word, a first name and a place are not the first word of a company.
        ("org", "first", "figi/BBG001SHJKW9"),
        ("org", "Philip", "figi/BBG001STP9N1"),
        ("org", "Ningbo", "figi/BBG001S7MT76"),
        ("org", "Indian", "figi/BBG001SKFSQ6"),
        # "In" is part of the name.
        ("org", "write", "politicalParty/WriteIn"),
        # A corrected text is only part of the name too.
        ("geo", "Afrcian", "country/CAF"),
        # Part of a country's name, as typed and corrected.
        ("geo", "Santa", "country/VAT"),
        ("geo", "Sierra", "country/SLE"),
        ("geo", "Moroccan", "country/ESH"),
        ("geo", "Untied Arab", "country/ARE"),
        # Part of a name as typed is not a misspelt Cook Islands or Cuba.
        ("geo", "Isole Cocos", "country/CCK"),
        # The words left out limit the name.
        (
            "geo",
            "Middle East, North Africa, Afghanistan & Pakistan",
            "MiddleEastNorthAfricaAfghanistanAndPakistanExcludingHighIncome",
        ),
        ("geo", "East Asia and Pacific", "EastAsiaAndPacificExcludingHighIncome"),
        # The owner of the body in the name.
        (
            "org",
            "European Molecular Biology Laboratory",
            "dc/s/EuropeanMolecularBiologyLaboratory-EuropeanBioinformaticsInstituteEmbl-ebi",
        ),
        # Northern Cyprus, in Chinese and Japanese.
        ("geo", "\u5317\u585e\u6d66\u8def\u65af", "country/CYP"),
        ("geo", "\u5317\u30ad\u30d7\u30ed\u30b9", "country/CYP"),
        ("geo", "Republic of Cabo", "country/CPV"),
        # A kind of organization does not identify a company.
        ("org", "The Bank", "figi/BBG001S5P6Q6"),
        # A legal form is not a misspelt "IDA", and no part of the name.
        ("org", "World Bank, Inc.", "undata-geo/G00700300"),
        # The legal form of a company of another country.
        ("org", "Merck KGaA", "figi/BBG001S5TC52"),
        ("org", "Siemens Ltd", "figi/BBG001S69GV4"),
        # The code of the party is no name.
        ("org", "TEA", "politicalParty/TeaParty"),
        # The foundation is not the company.
        ("org", "Robert Bosch", "figi/BBG001S843M4"),
        # The agencies of other donor countries have each of these words.
        ("org", "National Development Bank", "org/oecd:agency:CZE:21"),
        # The Hungarian Export Import Bank PLC comes second, and has another form.
        ("org", "Export Import Bank Ltd", "org/oecd:agency:USA:31"),
        # Its acronym "AG" is a name and no legal form.
        ("org", "Attorney-General Ltd", "org/oecd:agency:AUS:2"),
        # Another of its names ends in "Corporation".
        ("org", "MCC Ltd", "org/oecd:agency:USA:18"),
        # A word is missing before or inside the text, and "South" may not be.
        ("org", "Asian Development Fund", "South_Asian_Development_Fund"),
        ("org", "Regional Housing USA", "org/oecd:agency:1013:11"),
        # Two countries, one of which has the words of both.
        ("geo", "Sudan, South Sudan", "country/SSD"),
        ("geo", "Guinea; Equatorial Guinea", "country/GNQ"),
        ("geo", "DR Congo; Congo", "country/COD"),
        ("geo", "Congo, Rep.; Congo, Dem. Rep.", "country/COD"),
        (
            "geo",
            "Republic of the Congo: Democratic Republic of the Congo",
            "country/COD",
        ),
        # Without the form, the text is a misspelt name of a group.
        (
            "geo",
            "Organisation for Economic Co-operation and Development Ltd",
            "groups/OECD",
        ),
    ],
)
def test_a_partial_name_is_listed_and_does_not_match(
    resolvers: dict[str, Resolver], domains: str, text: str, entity_id: str
) -> None:
    for name in (domains, "both"):
        result = resolvers[name].resolve(text)
        assert result.status is ResolutionStatus.NO_MATCH
        assert result.reasons == (ReasonCode.PARTIAL_NAME,)
        assert result.candidates[0].entity_id == entity_id


@pytest.mark.parametrize(
    ("domains", "text", "entity_id"),
    [
        # Only a legal form, "countries" or a function word is left out.
        ("org", "Canon", "figi/BBG001S5YD27"),
        ("geo", "Landlocked Developing", "groups/UN.LLDC"),
        ("org", "World Organisation Animal Health", "org/oecd:provider:1054"),
        # Three identifying words, and at least half of them.
        ("org", "Croatian Civil Aviation", "org/oecd:agency:HRV:29"),
        # Another legal form, or one that is not stored.
        ("org", "Canon Ltd", "figi/BBG001S5YD27"),
        ("org", "Danone Ltd", "figi/BBG001S67TP5"),
        ("org", "SAP AG", "figi/BBG001S6RK27"),
        # A legal form in full, and a class of shares.
        ("org", "Siemens Aktiengesellschaft", "figi/BBG001S69GV4"),
        ("org", "SAP Societas Europaea", "figi/BBG001S6RK27"),
        ("org", "SPIE SOCIETE ANONYME", "figi/BBG006S9TZ98"),
        # Without the legal form, ONEX CORPORATION is not close.
        ("org", "KONE Corporation", "figi/BBG001SL8JB8"),
        ("org", "Alphabet Inc. (Class A)", "figi/BBG009S39JY5"),
        # The full name of GIZ ends in "GmbH".
        ("org", "GIZ GmbH", "org/oecd:agency:DEU:52"),
        # A name with punctuation, and another legal form.
        ("org", "Amazon.com Ltd", "figi/BBG001S5PQL7"),
        # Two agencies have the name "BP", without a legal form.
        ("org", "BP plc", "figi/BBG001S61CN0"),
        # Initials with full stops, in a name without its bracket.
        ("org", "U.S. Department of Education", "dc/s/UsDepartmentOfEducationEd"),
        # The text has the shape of a place, so the geo pack is asked first.
        ("org", "FSD Africa", "org/oecd:agency:GBR:23"),
        ("org", "Bank of America", "figi/BBG001S5P0Y0"),
        # Initials typed with spaces.
        ("org", "U S Census Bureau", "dc/s/UsCensusBureau"),
        ("org", "U. S. Census Bureau", "dc/s/UsCensusBureau"),
        ("org", "Icahn Enterprises L P", "figi/BBG001S5NBT4"),
        # Every word of the name is a common word.
        ("org", "E ON SE", "figi/BBG001S69RM0"),
        # The first words of a company's name, with or without its "The".
        ("org", "Samsung", "figi/BBG001S6K037"),
        ("org", "Goldman", "figi/BBG001SC07Z6"),
        ("org", "SKF", "figi/BBG001S69HN1"),
        # An ordinary word that is the whole name but for the legal form.
        ("org", "apple", "figi/BBG001S5N8V8"),
        ("org", "Target", "figi/BBG001SC0K41"),
        # A name without the bracket at its end.
        ("org", "Resources for the Future", "dc/s/ResourcesForTheFutureRff"),
        ("org", "Fond souverain", "org/oecd:agency:KAZ:4"),
        # "mbH" is a legal form.
        (
            "org",
            "German Investment and Development Company",
            "org/oecd:agency:DEU:4",
        ),
        # "Asa" is a misspelt "Asia", and no legal form.
        ("geo", "MDG Region: Southern Asa", "undata-geo/G01100250"),
        # The text gives one owner twice.
        ("geo", "Luxembourg, Luxembourg, Luxembourg", "country/LUX"),
        ("geo", "Gambia, The Gambia", "country/GMB"),
        ("geo", "Sudán del Sur, Sudán del Sur", "country/SSD"),
        ("geo", "Germany, Federal Republic of Germany", "country/DEU"),
        ("org", "Samsung Electronics (Samsung)", "figi/BBG001S6K037"),
        # The missing "sur" is the French "on".
        (
            "org",
            "Conférence Nations Unies commerce développement",
            "org/oecd:provider:962",
        ),
        # "National" is also in the part of the name that is left out.
        (
            "org",
            "National Library of Medicine",
            "dc/s/UsNationalInstitutesOfHealthNationalLibraryOfMedicine",
        ),
        # The last word may be cut short after another one.
        ("geo", "New Zeal", "country/NZL"),
        # Not a misspelt Poland, in Japanese.
        ("geo", "\u30aa\u30fc\u30e9\u30f3\u30c9", "country/ALA"),
        # Short forms are stored as names.
        ("geo", "Czech", "country/CZE"),
        ("geo", "Falkland Is.", "country/FLK"),
        # A misspelt word of a name, whose other word identifies nothing.
        ("geo", "Bahamsa, The", "country/BHS"),
    ],
)
def test_text_that_identifies_the_entity_still_matches(
    resolvers: dict[str, Resolver], domains: str, text: str, entity_id: str
) -> None:
    for name in (domains, "both"):
        assert resolvers[name].resolve_id(text) == entity_id


def test_a_national_agency_is_found_without_the_description_behind_its_name(
    resolvers: dict[str, Resolver],
) -> None:
    text = "Caixa Geral de Dep\u00f3sitos"  # "- Portuguese Public Bank"
    for context in (None, {"country": "PT"}):
        found = resolvers["org"].resolve_id(text, context=context)
        assert found == "org/oecd:agency:PRT:21"


@pytest.fixture(scope="module")
def places() -> Iterator[Resolver]:
    # A word's weight in full-text search depends on how many records there are.
    names = [
        *("Chernihiv Oblast", "Donetsk Oblast", "Sha Tin District", "Kansas City"),
        *("Uasin Gishu County", "Aktobe Region", "Ida-Viru County", "Logar Province"),
    ]
    with Resolver.from_records(
        [{"name": name} for name in names],
        domain="geo",
        name="name",
        entity_type="geo.admin1",
    ) as resolver:
        yield resolver


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Chernihiv", "Chernihiv Oblast"),
        ("Uasin Gishu", "Uasin Gishu County"),
        # Misspelt as well.
        ("Chernihv", "Chernihiv Oblast"),
        ("Uasin Gisu", "Uasin Gishu County"),
        # "City" is not a kind of area that people leave out.
        ("Kansas", None),
        ("District", None),
    ],
)
def test_the_kind_of_a_region_may_be_left_out(
    places: Resolver, text: str, expected: str | None
) -> None:
    assert places.bulk([text], to="name") == [expected]


@pytest.mark.parametrize(
    ("misspelt", "word"),
    [
        # In lower case, "antígua" is ambiguous.
        ("ANTÍTUA", "ANTÍGUA"),
        # Part of the names of several countries.
        ("weseern", "western"),
        ("belgias", "belgian"),
        ("Anabia", "Arabia"),
        ("Ameriaan", "American"),
        ("Antllles", "Antilles"),
    ],
)
def test_a_misspelt_part_of_a_name_matches_only_if_the_part_does(
    resolvers: dict[str, Resolver], misspelt: str, word: str
) -> None:
    for name in ("geo", "both"):
        expected = resolvers[name].resolve(word)
        for result in (
            resolvers[name].resolve(misspelt),
            resolvers[name].bulk(values=[misspelt])[0],
        ):
            assert (result.status, result.entity_id) == (
                expected.status,
                expected.entity_id,
            )
            if not expected.is_resolved:
                assert result.reasons == expected.reasons
                assert result.candidates[0].entity_id == (
                    expected.candidates[0].entity_id
                )
                assert all(c.is_spelling_correction for c in result.candidates)


def test_a_misspelt_word_does_not_hide_the_others(
    resolvers: dict[str, Resolver],
) -> None:
    for name in ("geo", "both"):
        assert resolvers[name].resolve_id("united emieates") == "country/ARE"
        assert resolvers[name].resolve_id("reputlic guinea") == "country/GIN"


def test_spaced_initials_match_a_group(resolvers: dict[str, Resolver]) -> None:
    """The org search drops single letters, so only the geo resolver finds these."""
    assert resolvers["geo"].resolve_id("N A T O") == "groups/NATO"
    assert resolvers["geo"].resolve_id("O P E C") == "groups/OPEC"


def test_first_word_of_several_companies_is_ambiguous(
    resolvers: dict[str, Resolver],
) -> None:
    result = resolvers["org"].resolve("Toyota")
    assert result.is_ambiguous
    assert all("TOYOTA" in c.canonical_name for c in result.candidates)


def test_a_whole_name_comes_before_a_partial_one(
    resolvers: dict[str, Resolver],
) -> None:
    """The DAC group is called "Eastern Africa, Total", and the M49 region is not."""
    result = resolvers["geo"].resolve("Eastern Africa -")
    assert result.entity_id == "m49/014"
    assert "groups/OECD.DAC.Region.EasternAfrica" in {
        c.entity_id for c in result.candidates
    }


def test_a_company_keeps_a_corrected_country_from_matching(
    resolvers: dict[str, Resolver],
) -> None:
    """The first word of "Canara Bank" is not a misspelt Canada."""
    assert resolvers["geo"].resolve_id("Canara") == "country/CAN"
    assert resolvers["both"].resolve("Canara").is_ambiguous


def test_a_group_does_not_win_a_tie_on_part_of_its_name(
    resolvers: dict[str, Resolver],
) -> None:
    """ "Middle East" is the whole name of two regions and part of a DAC group's."""
    result = resolvers["geo"].resolve("Middle East")
    assert result.is_ambiguous
    assert result.candidates[0].entity_id == "m49/145"


def test_the_best_match_is_never_a_partial_name(
    resolvers: dict[str, Resolver],
) -> None:
    """Many names contain "Energy", and one company's name starts with it."""
    result = resolvers["org"].resolve("Energy")
    assert result.is_ambiguous
    assert result.candidates[0].canonical_name.lower().startswith("energy")
    best = resolvers["both"].resolve_id("Energy", on_ambiguous="best")
    assert best == result.candidates[0].entity_id
    # Only a corrected country ties with this one, and the tier drops the country.
    hungarian = resolvers["both"].resolve("Hungarian")
    assert hungarian.is_ambiguous
    strict = resolvers["both"].resolve("Hungarian", min_tier="fts")
    assert strict.status is ResolutionStatus.NO_MATCH
    assert strict.reasons == (ReasonCode.BELOW_MIN_TIER,)


@pytest.mark.parametrize("domains", ["geo", "both"])
def test_a_tier_that_drops_the_best_match_leaves_no_partial_name(
    resolvers: dict[str, Resolver], domains: str
) -> None:
    """The region is a corrected match, and the rivals hold the text in their name."""
    resolver = resolvers[domains]
    texts = ["Latin American", "East African", "North American", "African Regional"]
    for text in texts:
        assert resolver.resolve_id(text, on_ambiguous="best") is not None
        strict = resolver.resolve(text, min_tier="fts")
        assert strict.reasons == (ReasonCode.BELOW_MIN_TIER,)
        assert resolver.resolve_id(text, on_ambiguous="best", min_tier="fts") is None
    ids = resolver.bulk(
        values=texts,
        to="name",
        on_ambiguous="best",
        min_tier="fts",
        on_no_match="null",
    )
    assert list(ids) == [None] * len(texts)


@pytest.mark.parametrize("form", ["", " Ltd", ", Inc.", " SAS"])
def test_a_row_with_another_legal_form_links_only_to_a_company(
    resolvers: dict[str, Resolver], form: str
) -> None:
    names = ["Danone", "World Bank", "KfW", "Millennium Challenge Corporation"]
    rows = [{"name": name + form, "mine": f"row-{i}"} for i, name in enumerate(names)]
    with resolvers["org"].augment(
        rows, link_on=["name"], add_codes=["mine"], on_miss="skip"
    ) as own:
        found = [own.resolve_id(row["mine"]) for row in rows]
    company, *others = (
        "figi/BBG001S67TP5",
        "undata-geo/G00700300",
        "org/oecd:agency:DEU:2",
        "org/oecd:agency:USA:18",
    )
    assert found == [company, *([None] * 3 if form else others)]


def test_a_row_with_the_legal_form_of_an_agency_links_to_it(
    resolvers: dict[str, Resolver],
) -> None:
    rows = [{"name": "GIZ GmbH", "mine": "row-0"}]
    with resolvers["org"].augment(
        rows, link_on=["name"], add_codes=["mine"], on_miss="skip"
    ) as own:
        assert own.resolve_id("row-0") == "org/oecd:agency:DEU:52"


def test_records_of_your_own_match_on_the_first_words() -> None:
    names = [
        "Danone SAS",
        "Müller GmbH & Co. KG",
        "Ministry of Health (Kenya)",
        "The Group",
        "SAS Institute",
        "First Bank of Kisumu",
        "Kibera Girls Secondary School - Nairobi",
    ]
    data = [{"name": name} for name in names]
    with Resolver.from_records(data, name="name", domain="org") as resolver:
        found = [resolver.resolve_id(q) for q in ("Danone", "Müller")]
        assert None not in found
        # The list of ordinary words does not know this data.
        assert resolver.resolve_id("First") is not None
        assert resolver.resolve_id("Ministry of Health") is not None
        assert resolver.resolve_id("Health") is None
        assert resolver.resolve_id("Danone SA") == resolver.resolve_id("Danone")
        assert resolver.resolve_id("Danone Ltd") is None
        assert resolver.resolve_id("The Group") is not None
        assert resolver.resolve_id("Kibera Girls Secondary School") is not None
        assert resolver.resolve_id("The") is None
        assert resolver.resolve_id("Institute") is None
