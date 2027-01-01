"""parse() and suggest() read a name in the forms in which resolve() does."""

import time

import pytest

from resolvekit import Resolver


@pytest.fixture(scope="module")
def resolver():
    with Resolver.auto(warm=False) as opened:
        yield opened


@pytest.mark.parametrize(
    ("form", "entity_id"),
    [
        ("Korea (Democratic People's Republic of)", "country/PRK"),
        ("Korea (North)", "country/PRK"),
        ("Peoples Republic of China", "country/CHN"),
        ("Peoples\u2019 Republic of China", "country/CHN"),
        ("People Republic of China", "country/CHN"),
        ("Democratic Peoples' Republic of Korea", "country/PRK"),
        ("Korea [North]", "country/PRK"),
        ("Virgin Islands (U.S.)", "country/VIR"),
        ("Congo, Democratic Republic of", "country/COD"),
        ("Congo Republic of", "country/COG"),
        ("Tanzania, United Rep. of", "country/TZA"),
        ("Iran (Islamic Rep. of)", "country/IRN"),
        ("Intl Monetary Fund", "org/oecd:provider:907"),
        ("\uff2b\uff4f\uff52\uff45\uff41 (Republic\u00ad of)", "country/KOR"),
    ],
)
def test_parse_finds_the_forms_that_resolve_reads(resolver, form, entity_id):
    assert resolver.resolve_id(form) == entity_id
    text = f"Officials said that {form} was mentioned."
    [entity] = resolver.parse(text).entities
    assert (entity.surface, entity.entity_id) == (form, entity_id)


def test_parse_reads_a_roman_numeral_of_a_stored_name_as_a_number():
    records = [{"id": "a", "name": "Clinic Ward IV"}]
    with Resolver.from_records(records, id="id", name="name") as own:
        [entity] = own.parse("They met in Clinic Ward 4 today.").entities
    assert entity.surface == "Clinic Ward 4"


def test_parse_keeps_the_full_stop_of_a_stored_abbreviation():
    records = [{"id": "a", "name": "Kenya Dept"}]
    with Resolver.from_records(records, id="id", name="name") as own:
        [entity] = own.parse("In Kenya Dept. it").entities
    assert entity.surface == "Kenya Dept."


@pytest.mark.parametrize(
    ("text", "surfaces"),
    [
        ("Kenya, Uganda, Korea, South Africa", "Kenya|Uganda|Korea|South Africa"),
        ("China, Taiwan", "China|Taiwan"),
        ("Korea, Republic of Kenya", "Korea|Republic of Kenya"),
        ("He left Korea. Republic of Korea", "Korea|Republic of Korea"),
        ("The Cook is in Niger.", "Niger"),
        ("In America, Latin music is popular.", "America"),
        ("Flying from Samoa, American passengers waited.", "Samoa"),
        ("In Samoa American tourists arrived.", "Samoa"),
        ("SUDAN, SOUTH OF KHARTOUM", "SUDAN"),
        ("Fiji\nSamoa\nAmerican Airlines", "Fiji|Samoa"),
        ("Flights to Samoa/American Airlines", "Samoa"),
        ("In Guinea, Republic of Texas flags", "Guinea"),
        ("Trinidad, Tobago and Jamaica", "Trinidad|Jamaica"),
        # A line or a cell has nothing else.
        ("Kenya; Sudan, South; Fiji", "Kenya|Sudan, South|Fiji"),
        ("Fiji\nSudan, South\nKenya", "Fiji|Sudan, South|Kenya"),
        # The names of variables and files.
        ("DATA_COMMONS and UN_Children_Fund", ""),
        ("Japan\nTaiwan\nChina", "Japan|Taiwan|China"),
        ("Korea\nNorth\nSouth", "Korea"),
        (
            "Virgin Islands\tUnited States\nU.S.\tSamoa",
            "Virgin Islands|United States|U.S.|Samoa",
        ),
        ("Kenya: Republic\nSudan: Republic\nGuinea", "Kenya|Sudan|Guinea"),
        ("Congo, Democratic\nRepublic of", "Congo, Democratic\nRepublic of"),
        ("Hong Kong - China", "Hong Kong|China"),
        ("Kenya|Hong Kong/China|Mali", "Kenya|Hong Kong|China|Mali"),
        ("Talks opened in the South of Sudan.", "Sudan"),
        ("We the Peoples of the United Nations", "United Nations"),
    ],
)
def test_parse_joins_no_other_words_to_a_name(resolver, text, surfaces):
    found = [entity.surface for entity in resolver.parse(text).entities]
    assert "|".join(found) == surfaces


@pytest.mark.parametrize(
    ("text", "entity_id"),
    [
        ("N Kor", "country/PRK"),
        ("St Luc", "country/LCA"),
        ("The Belize", "country/BLZ"),
    ],
)
def test_suggest_reads_the_forms_that_resolve_reads(resolver, text, entity_id):
    assert resolver.suggest(text)[0].entity_id == entity_id


def test_parse_joins_no_own_records_in_running_text():
    with Resolver.from_records(
        [{"name": "John Smith"}, {"name": "The Red House"}], name="name", cache=False
    ) as own:
        text = "Present: Alan Smith, John Brown. In the House, Red flags rose."
        assert not own.parse(text).entities


@pytest.mark.parametrize("words", ["S ", "S, ", "(Korea ", "Republic of "])
def test_parse_reads_repeated_words_in_linear_time(resolver, words):
    started = time.perf_counter()
    resolver.parse(words * 2_000)
    # Trying each reading of twelve words took minutes.
    assert time.perf_counter() - started < 10
