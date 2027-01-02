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
    assert {t: r.entity_id for t, r in results.items() if r.is_resolved} == {
        "Total Africa": "groups/OECD.DAC.Region.Africa"  # called "Africa, Total"
    }


@pytest.mark.parametrize(
    ("domains", "text", "entity_id"),
    [
        ("org", "Aviation", "org/oecd:agency:HRV:29"),
        ("geo", "Developing countries", "groups/UN.LLDC"),
        # Half of the four identifying words, but only two.
        ("org", "Civil aviation", "org/oecd:agency:HRV:29"),
        ("geo", "Total", "groups/OECD.DAC.Region.Asia"),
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
        # A corrected text is only part of the name too.
        ("geo", "Afrcian", "groups/AU"),
        # Part of a country's name, as typed and corrected.
        ("geo", "Santa", "country/SHN"),
        ("geo", "Sierra", "country/SLE"),
        ("geo", "Moroccan", "country/ESH"),
        ("geo", "Untied Arab", "country/ARE"),
        # Part of a name as typed is not a misspelt Cook Islands or Cuba.
        ("geo", "Isole Cocos", "country/CCK"),
        # The words left out limit the name.
        (
            "geo",
            "Middle East, North Africa, Afghanistan & Pakistan",
            "undata-geo/G00152000",
        ),
        ("geo", "East Asia and Pacific", "undata-geo/G00154000"),
        # "and" adds a place, and does not say where the first one lies.
        ("geo", "South-Eastern Asia and the", "m49/035"),
        ("geo", "Republic of Cabo", "country/CPV"),
        # A legal form is not a misspelt "IDA", and no part of the name.
        ("org", "World Bank, Inc.", "undata-geo/G00700300"),
        # The legal form of a company of another country.
        ("org", "Merck KGaA", "figi/BBG001S5TC52"),
        ("org", "Siemens Ltd", "figi/BBG001S69GV4"),
        # The code of the party is no name.
        ("org", "TEA", "politicalParty/TeaParty"),
        # The foundation is not the company.
        ("org", "Robert Bosch", "figi/BBG001S843M4"),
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
        ("org", "Alphabet Inc. (Class A)", "figi/BBG009S39JY5"),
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
        ("org", "Samsung Electronics", "figi/BBG001S6K037"),
        ("org", "Goldman Sachs", "figi/BBG001SC07Z6"),
        ("org", "SKF", "figi/BBG001S69HN1"),
        # An ordinary word that is the whole name but for the legal form.
        ("org", "apple", "figi/BBG001S5N8V8"),
        ("org", "Target", "figi/BBG001SC0K41"),
        # A name without the bracket at its end.
        ("org", "Resources for the Future", "dc/s/ResourcesForTheFutureRff"),
        ("org", "Fond souverain", "org/oecd:agency:KAZ:4"),
        # "Asa" is a misspelt "Asia", and no legal form.
        ("geo", "MDG Region: Southern Asa", "undata-geo/G01100250"),
        # The text gives one owner twice.
        ("geo", "Luxembourg, Luxembourg, Luxembourg", "country/LUX"),
        ("geo", "Gambia, The Gambia", "country/GMB"),
        ("geo", "Sudán del Sur, Sudán del Sur", "country/SSD"),
        ("geo", "Germany, Federal Republic of Germany", "country/DEU"),
        ("org", "Samsung Electronics (Samsung)", "figi/BBG001S6K037"),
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


@pytest.mark.parametrize(
    ("domains", "text", "entity_id"),
    [
        # Northern Cyprus, in Chinese and Japanese.
        ("geo", "\u5317\u585e\u6d66\u8def\u65af", "country/CYP"),
        ("geo", "\u5317\u30ad\u30d7\u30ed\u30b9", "country/CYP"),
        # "In" is part of the name.
        ("org", "write", "politicalParty/WriteIn"),
        # "Furr" is no misspelt "für".
        ("org", "Furr Development Agency", "org/oecd:agency:CZE:1"),
        # A kind of organization does not identify a company.
        ("org", "The Bank", "figi/BBG001S6HYW5"),
        # One word of a longer name.
        ("org", "Samsung", "figi/BBG001S6K037"),
        ("org", "KONE Corporation", "figi/BBG001SL8JB8"),
        ("org", "GIZ GmbH", "org/oecd:agency:DEU:52"),
        # The name in brackets is a whole one.
        (
            "org",
            "German Investment and Development Company",
            "org/oecd:agency:DEU:4",
        ),
        # A body of one country is not that of a continent.
        ("both", "National Bank of Europe", "org/oecd:agency:CZE:10"),
        # What stands behind the dash is a part of the body, and no description.
        (
            "org",
            "European Molecular Biology Laboratory",
            "dc/s/EuropeanMolecularBiologyLaboratory-"
            "EuropeanBioinformaticsInstituteEmbl-ebi",
        ),
        # The form of a state behind the name, which the country lacks.
        ("geo", "Kuba Kingdom", "country/CUB"),
        # The other Korea has "People's" in its name.
        ("geo", "People's Republic of Korea", "country/PRK"),
    ],
)
def test_a_text_with_a_word_more_or_less_lists_the_name(
    resolvers: dict[str, Resolver], domains: str, text: str, entity_id: str
) -> None:
    result = resolvers[domains].resolve(text)
    assert result.status is ResolutionStatus.NO_MATCH
    assert result.candidates[0].entity_id == entity_id


def test_a_national_agency_is_found_without_the_description_behind_its_name(
    resolvers: dict[str, Resolver],
) -> None:
    for text, agency in (
        ("Caixa Geral de Dep\u00f3sitos", 21),  # "- Portuguese Public Bank"
        ("Banco Portugu\u00eas de Fomento", 22),  # "- Development Bank"
    ):
        for context in (None, {"country": "PT"}):
            found = resolvers["org"].resolve_id(text, context=context)
            assert found == f"org/oecd:agency:PRT:{agency}"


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
        ("Kansas", "Kansas City"),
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
                listed = {candidate.entity_id for candidate in result.candidates}
                assert expected.candidates[0].entity_id in listed


def test_a_misspelt_word_does_not_hide_the_others(
    resolvers: dict[str, Resolver],
) -> None:
    for name in ("geo", "both"):
        found = resolvers[name].resolve("united emieates").candidates
        assert found[0].entity_id == "country/ARE"
        assert resolvers[name].resolve_id("reputlic guinea") == "country/GIN"


def test_spaced_initials_match_a_group(resolvers: dict[str, Resolver]) -> None:
    for name in ("geo", "both"):
        assert resolvers[name].resolve_id("N A T O") == "groups/NATO"
        assert resolvers[name].resolve_id("O P E C") == "groups/OPEC"


def test_first_word_of_several_companies_lists_them(
    resolvers: dict[str, Resolver],
) -> None:
    result = resolvers["org"].resolve("Toyota")
    assert result.status is ResolutionStatus.NO_MATCH
    assert len(result.candidates) > 2
    assert all("TOY" in c.canonical_name for c in result.candidates)


def test_a_whole_name_comes_before_a_partial_one(
    resolvers: dict[str, Resolver],
) -> None:
    """The DAC group is called "Eastern Africa, Total", and the M49 region is not."""
    assert resolvers["geo"].resolve_id("Eastern Africa -") == "m49/014"


def test_the_start_of_the_name_of_a_company_is_no_misspelt_country(
    resolvers: dict[str, Resolver],
) -> None:
    """The first word of "Canara Bank" is not a misspelt Canada."""
    listed = resolvers["geo"].resolve("Canara").candidates
    assert listed[0].entity_id == "country/CAN"
    canara = resolvers["both"].resolve("Canara")
    assert canara.candidates[0].canonical_name == "CANARA BANK"


def test_a_group_does_not_win_on_part_of_its_name(
    resolvers: dict[str, Resolver],
) -> None:
    """ "Middle East" is the whole name of two regions and part of a DAC group's."""
    assert resolvers["geo"].resolve_id("Middle East") == "m49/145"


@pytest.mark.parametrize("domains", ["geo", "both"])
def test_a_tier_that_drops_the_best_match_leaves_no_partial_name(
    resolvers: dict[str, Resolver], domains: str
) -> None:
    """The region is a corrected match, and other names hold words of the text."""
    resolver = resolvers[domains]
    texts = ["Latin Amrica", "Eastern Afrca", "Northern Amrica"]
    for text in texts:
        assert resolver.resolve_id(text) is not None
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
        "Busia Clinic",
        "Busia Girls Secondary School",
    ]
    data = [{"name": name} for name in names]
    with Resolver.from_records(data, name="name", domain="org") as resolver:
        found = [resolver.resolve_id(q) for q in ("Danone", "Müller")]
        assert None not in found
        # The list of ordinary words does not know this data.
        assert resolver.resolve_id("First") is not None
        assert resolver.resolve_id("Ministry of Health") is not None
        assert resolver.resolve_id("Health") is None
        for text in ("Danone SA", "Danone Ltd"):  # another legal form
            listed = resolver.resolve(text)
            assert listed.entity_id is None
            assert listed.candidates[0].canonical_name == "Danone SAS"
        assert resolver.resolve_id("The Group") is not None
        assert resolver.resolve_id("Kibera Girls Secondary School") is not None
        assert resolver.resolve_id("The") is None
        assert resolver.resolve_id("Institute") is None
        shared = resolver.resolve("Busia")  # the shorter name is no closer
        assert shared.is_ambiguous
        assert len(shared.candidates) == 2


@pytest.mark.parametrize(
    ("names", "text", "expected"),
    [
        # "a" and "d" are also words that say nothing, as in French.
        (("Hepatitis A", "Hepatitis B"), "Hepatitis", {"Hepatitis A", "Hepatitis B"}),
        (("Plan D", "Plan E", "Plan F"), "Plan", {"Plan D", "Plan E", "Plan F"}),
        (("Plan D", "Plan E", "Plan F"), "Plan E", {"Plan E"}),
        # Two numbers are no third one.
        (("Ward 12", "Ward 3"), "Ward 1, 2", set()),
        (("Ward 12", "Ward 3"), "Ward 1/2", set()),
        (("Group 1", "Group 11"), "Group 1, 1", set()),
        (("Item 1.5", "Item 15"), "Item 1,5", {"Item 1.5"}),
        (("Form 1000", "Form 2000"), "Form 1,000", {"Form 1000"}),
        (("Form 1000, Part B", "Form 2"), "Form 1,000, Part B", {"Form 1000, Part B"}),
        (("Dose 0.125", "Dose 125"), "Dose 0,125", {"Dose 0.125"}),
        (("Ward 1, 2", "Ward 12"), "Ward 1,2", {"Ward 1, 2"}),
        (("Wards 1,2,3", "Wards 123"), "Wards 1, 2, 3", {"Wards 1,2,3"}),
        (("Site A1", "Site A2"), "Site A 1", {"Site A1"}),
        (("Site A1", "Site A2"), "Site A-1", {"Site A1"}),
    ],
)
def test_letters_and_numbers_tell_your_records_apart(
    names: tuple[str, ...], text: str, expected: set[str]
) -> None:
    with Resolver.from_records([{"n": n} for n in names], name="n") as resolver:
        result = resolver.resolve(text)
    found = result.candidates if result.status is not ResolutionStatus.NO_MATCH else ()
    assert {c.canonical_name for c in found} == expected


@pytest.fixture(scope="module")
def donors() -> Iterator[Resolver]:
    names = [
        "Foreign, Commonwealth & Development Office",
        "Foundation for Innovative New Diagnostics",
        "Aster Marine Services",
        "Nairobi County Hospital",
        "Trust Bank of the Lakes",
        "Zyntrax Corporation",
        "Private companies and agencies",
    ]
    with Resolver.from_records(
        [{"name": name} for name in names], name="name", domain="donor"
    ) as resolver:
        yield resolver


@pytest.mark.parametrize(
    ("text", "listed"),
    [
        # Many companies are foreign.
        ("foreign companies", "Foreign, Commonwealth & Development Office"),
        # The word only says what kind of body it is.
        ("foundations", "Foundation for Innovative New Diagnostics"),
        ("foundation", "Foundation for Innovative New Diagnostics"),
    ],
)
def test_a_general_word_does_not_stand_for_a_longer_own_name(
    donors: Resolver, text: str, listed: str
) -> None:
    result = donors.resolve(text)
    assert result.status is ResolutionStatus.NO_MATCH
    assert result.candidates[0].canonical_name == listed


@pytest.mark.parametrize(
    "text",
    [
        "Nairobi",
        "Nairobi County",
        "Nairbi",
        "Aster Marine Ltd",
        "Trust Bank",
        "Zyntrax companies",
        "Private companies",
    ],
)
def test_the_start_of_an_own_name_stands_for_it(donors: Resolver, text: str) -> None:
    assert donors.resolve(text).is_resolved
