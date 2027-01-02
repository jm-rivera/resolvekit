"""Which loaded domain answers for a name that several of them could match."""

import gc
import json
import logging
import pickle
import sqlite3
import weakref
from collections.abc import Iterator
from contextlib import closing
from importlib.resources import files
from pathlib import Path

import pytest

from resolvekit import Resolver, ResolverSpec, SentinelBlocklist
from resolvekit._core import module_registry
from resolvekit._core.model import (
    MatchTier,
    ReasonCode,
    ResolutionStatus,
)
from resolvekit._core.store.sqlite import SQLiteEntityStore
from resolvekit.builder.utils import sha256_file
from resolvekit.capabilities import Corrections, Reject
from resolvekit.errors import ResolutionError
from resolvekit.evals import Ambiguous, Case, Dataset, QualityError, Resolved
from resolvekit.specs import EntityType, Modules, RecordSource

_COUNTRIES = Path(str(files("resolvekit"))) / "_data" / "geo" / "countries"

_NAMES = {
    "ECOWAS": "ec",
    "Care Australia": "in",
    "Save the Children Somalia": "no",
    "Bancoland": "usa",
    "Republique tcheque": "rtq",
}
_CODES = ["a7", "xab", "c-1", "c-2", "c-3"]


@pytest.fixture(scope="module")
def custom() -> Iterator[Resolver]:
    """The caller's own organizations beside the bundled countries."""
    rows = [
        {"id": f"mine/{i}", "name": name, "alias": alias, "sku": _CODES[i]}
        for i, (name, alias) in enumerate(_NAMES.items())
    ]
    with (
        Resolver.from_records(
            rows,
            domain="org",
            name="name",
            id="id",
            aliases="alias",
            codes=["sku"],
            cache=False,
            warm=False,
        ) as orgs,
        Resolver.from_datapacks(
            datapack_paths=[_COUNTRIES, orgs._selection.bases[0].load_path],
            warm=False,
        ) as resolver,
    ):
        yield resolver


@pytest.fixture(scope="module")
def bundled() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as resolver:
        yield resolver


@pytest.fixture(scope="module")
def geo_only() -> Iterator[Resolver]:
    with Resolver.auto(domains=["geo"], warm=False) as resolver:
        yield resolver


@pytest.mark.parametrize("text", [*_NAMES, *_NAMES.values()])
def test_custom_org_is_found_by_every_name_and_alias(custom, text):
    owner = next(
        f"org/mine/{i}" for i, item in enumerate(_NAMES.items()) if text in item
    )
    assert custom.resolve_id(text) == owner


@pytest.mark.parametrize("text", ["a7", "xab"])
def test_custom_org_is_found_by_a_short_code_in_lowercase(custom, text):
    assert custom.resolve_id(text) == f"org/mine/{_CODES.index(text)}"


def test_custom_alias_equal_to_a_code_stays_ambiguous(custom):
    result = custom.resolve("EC")
    assert result.is_ambiguous
    assert {c.entity_id for c in result.candidates} == {"country/ECU", "org/mine/0"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ORANGE", "figi/BBG001S8C6V8"),
        ("Arcadia", "org/oecd:provider:1637"),
        ("ECOWAS", "undata-geo/G00500250"),
        ("DANIDA", "org/oecd:agency:DNK:2"),
        ("Bank of Thailand", "org/oecd:agency:THA:22"),
        # These names are stored with their punctuation.
        (
            "Central Statistics Office (CSO), Ireland",
            "dc/s/CentralStatisticsOfficeCsoIreland",
        ),
        ("U.S. Department of Labor (DOL)", "org/oecd:agency:USA:17"),
    ],
)
def test_bundled_org_name_resolves_to_its_owner(bundled, text, expected):
    result = bundled.resolve(text)
    assert result.entity_id == expected
    assert result.match_tier in {MatchTier.EXACT_CODE, MatchTier.EXACT_NAME}


@pytest.mark.parametrize("module", ["companies", "data_sources"])
def test_every_canonical_name_matches_exactly(bundled, module):
    database = _COUNTRIES.parents[1] / "org" / module / "entities.sqlite"
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as db:
        names = db.execute("SELECT entity_id, canonical_name FROM entities").fetchall()
    missed = []
    for entity_id, name in names:
        result = bundled.resolve(name)
        exact = {
            c.entity_id
            for c in result.candidates
            if c.match_tier in {MatchTier.EXACT_CODE, MatchTier.EXACT_NAME}
        }
        if entity_id not in exact:
            missed.append(name)
    assert not missed


@pytest.mark.parametrize(
    ("text", "context", "expected"),
    [
        ("Russia", {"country": "RU"}, "country/RUS"),
        ("Thailand", {"country": "TH"}, "country/THA"),
        ("Bulgaria", {"country": "BGR"}, "country/BGR"),
        ("RU", {"country": "RU"}, "country/RUS"),
        # The agency does not stand in for a country that the context rules out.
        ("Russia", {"country": "FR"}, None),
        # Nor do the organizations with "Japan" in their names.
        ("Japan", {"country": "FR"}, None),
        # A parent does not contain itself, so its agency is meant.
        ("Russia", {"parent_ids": ["country/RUS"]}, "org/oecd:agency:RUS:1"),
        # Both filters apply, and Russia is not inside itself.
        (
            "Russia",
            {"parent_ids": ["country/RUS"], "country": "RU"},
            "org/oecd:agency:RUS:1",
        ),
        ("France", {"country": "FR", "parent_ids": ["m49/155"]}, "country/FRA"),
        ("France", {"country": "KE", "parent_ids": ["m49/155"]}, None),
        ("Kenya", {"country": "KE", "parent_ids": ["m49/155"]}, None),
        ("United Kingdom", {"country": "UK"}, "country/GBR"),
        ("France", {"country": "UK"}, None),
        ("United Arab Emirates", {"country": "uae"}, "country/ARE"),
        ("Greece", {"country": "EL"}, "country/GRC"),
        ("Yugoslavia", {"country": "YU"}, "country/YUG"),
        # A stored name of other countries only does not mean the country asked for.
        ("Guinea", {"country": "GW"}, None),
        ("Sudan", {"country": "SS"}, None),
        ("Ireland", {"country": "GB"}, None),
        ("Republic of the Congo", {"country": "CD"}, None),
        ("Republic of Guinea", {"country": "GW"}, None),
        # Both Congos have this name.
        ("Congo", {"country": "CD"}, "country/COD"),
        ("Guinea-Bisau", {"country": "GW"}, "country/GNB"),
        ("Republic of Slovakia", {"country": "SK"}, "country/SVK"),
        # The text is a misspelt name of another country and part of this one's.
        ("Uited States", {"country": "MX"}, None),
        ("Espana", {"country": "MX"}, None),
        ("Pakitan", {"country": "BD"}, None),
        # Iran's Olympic code is also a name of Eritrea.
        ("IRI", {"country": "IR"}, "country/IRN"),
        # The store holds this code as "q142".
        ("wikidata:Q142", {"country": "FR"}, "country/FRA"),
        # Agencies that only have the text inside a long title do not tie with it.
        ("Southern Africa", None, "m49/018"),
    ],
)
def test_country_name_within_itself_is_not_its_agency(bundled, text, context, expected):
    assert bundled.resolve_id(text, context=context) == expected


# "Greenland" is part of the name of a company.
@pytest.mark.parametrize("text", ["Russia", "Malta", "Greenland"])
def test_nothing_stands_in_for_a_country_the_context_rules_out(bundled, text):
    france = {"country": "FR"}
    assert {
        bundled.resolve_id(text, context=france, domain=domain)
        for domain in (None, ["geo", "org"])
    } == {None}


@pytest.mark.parametrize(
    ("text", "owner"),
    [
        ("International Monetary Fund (IMF)", "org/oecd:provider:907"),
        ("World Food Programme (WFP)", "org/oecd:provider:966"),
    ],
)
def test_an_organization_named_in_full_is_no_stand_in(bundled, text, owner):
    # The geographic data has these bodies too, and the context rules them out there.
    assert bundled.resolve_id(text, context={"country": "FR"}) == owner


def test_own_record_stands_in_only_when_the_context_rules_out_a_place():
    rows = [
        {"id": "motors", "name": "Kaz Motors"},
        {"id": "house", "name": "Greenland Trading House"},
        {"id": "freight", "name": "Greenland Freight"},
    ]
    with (
        Resolver.from_records(
            rows, name="name", id="id", cache=False, warm=False
        ) as records,
        Resolver.from_datapacks(
            datapack_paths=[_COUNTRIES, records._selection.bases[0].load_path],
            warm=False,
        ) as resolver,
    ):
        # "kaz" is stored for Kazakhstan, but this text is not read as a code.
        assert resolver.resolve_id("Kaz") == "custom/motors"
        ruled_out = resolver.resolve("Greenland", context={"country": "FR"})
        assert ruled_out.status is ResolutionStatus.NO_MATCH


def test_own_record_ties_with_a_group_of_its_name_unless_its_type_is_preferred():
    names = ["European Commission", "NATO", "DAC", "Kenya"]
    rows = [{"id": name, "name": name} for name in names]
    source = RecordSource("rows", name="name", id="id", domain="donors")
    spec = ResolverSpec(sources=[Modules(), source])
    with Resolver.from_spec(spec, inputs={"rows": rows}) as resolver:
        for name in names:
            found = resolver.resolve(name)
            assert found.status is ResolutionStatus.AMBIGUOUS
            assert f"donors/{name}" in {c.entity_id for c in found.candidates}
            chosen = resolver.resolve_id(name, prefer_types="donors")
            assert chosen == f"donors/{name}"
        # A group of whose names none is in the rows.
        assert resolver.resolve_id("ASEAN") == "groups/ASEAN"


def test_user_alias_of_a_national_agency_still_ties_with_the_code():
    governments = _COUNTRIES.parents[1] / "org" / "governments"
    with (
        Resolver.from_datapacks(datapack_paths=[governments], warm=False) as base,
        base.augment(
            [{"name": "Norfund", "alias": "NO"}],
            link_on=["name"],
            columns={"name": "name"},
            add_aliases="alias",
            cache=False,
        ) as augmented,
    ):
        selection = augmented._selection
        packs = [*selection.bases, *selection.overlays]
        paths = [_COUNTRIES, *(pack.load_path for pack in packs)]
        with Resolver.from_datapacks(datapack_paths=paths, warm=False) as resolver:
            result = resolver.resolve("NO")
    assert result.is_ambiguous
    assert {c.entity_id for c in result.candidates} == {
        "country/NOR",
        "org/oecd:agency:NOR:8",
    }


@pytest.mark.parametrize(
    "text", ["in", "no", "and", "de", "ec", "eu", "Aus", "In", "No.", "p.s."]
)
def test_short_words_do_not_match_bundled_abbreviations(bundled, text):
    result = bundled.resolve(text)
    assert result.status is ResolutionStatus.NO_MATCH


def test_a_text_that_means_something_else_is_not_corrected_to_a_country(bundled):
    others = [
        "Luanda",
        "MANAMA",
        "Lagos",
        "Grækenland",
        "Гаяна",
        "Lwanda",
        "Тайюань",
        "médico",
        "index",
        "Woman",
        "seven",  # Part of a name of the G7.
        # Donor agencies have the names Malta and Cyprus.
        "Marta",
        "Cyrus",
        "Trevor",
        "Rivers",  # Many agencies have the name Divers.
        "آسيان",  # ASEAN, one letter from Asia.
        "الأمن",  # Security, close to Yemen.
        "البحرية",  # The navy, close to Bahrain.
        # Companies and a surname that the data lacks.
        "Nestlé",
        "Inditex",
        "Venesco LLC",
        "Ipsen (United Kingdom)",
        "Pearse",
        # A place whose name has a letter that the country's name lacks.
        "Ħamrun",
    ]
    misspelt = {
        "Rwnda": "country/RWA",
        "Columbia": "country/COL",
        "Hungry": "country/HUN",
        "Kenyan": "country/KEN",
        # Latvian and Tongan
        "Albānija": "country/ALB",
        "Pākisitani": "country/PAK",
        "Serbian": "country/SRB",
        "Isländer": "country/ISL",
        "Suede": "country/SWE",
        # The surname of few people.
        "Demark": "country/DNK",
    }
    result = bundled.bulk([*others, *misspelt])
    assert [r.entity_id for r in result] == [None] * len(others) + [*misspelt.values()]
    assert [bundled.resolve(text).entity_id for text in others] == [None] * len(others)
    assert bundled.snap(query="Luanda", candidates=["Rwanda", "Kenya"]) is None


def test_the_list_of_other_meanings_leaves_no_inexact_match(bundled, geo_only):
    """If this fails after a data change, run build_other_meanings again."""
    path = files("resolvekit._core.matching") / "data/other_meanings.json"
    texts = json.loads(path.read_text("utf-8"))["texts"]
    listed = [text for found in texts.values() for text in found]
    for resolver in (bundled, geo_only):
        matched = {
            text
            for text, r in zip(listed, resolver.bulk(listed), strict=True)
            if (r.is_ambiguous and not r.candidates)
            or (
                (r.is_resolved or r.is_ambiguous)
                and r.match_tier in (MatchTier.FTS, MatchTier.FUZZY)
                # A listed word can be part of a company's name.
                and (r.is_spelling_correction or resolver is geo_only)
            )
        }
        assert matched == set()


def test_a_similar_country_does_not_beat_places_that_share_a_name():
    """One letter away, two letters away, and the start of the country's name."""
    names = ("Lagos", "Corea-del-Norte", "Philippine")
    rows = [
        {"id": f"{name}-{kind}", "name": name, "kind": kind}
        for name in names
        for kind in ("geo.city", "geo.admin2")
    ]
    with (
        Resolver.from_records(
            rows,
            domain="geo",
            name="name",
            id="id",
            entity_type="kind",
            cache=False,
            warm=False,
        ) as places,
        Resolver.from_datapacks(
            datapack_paths=[_COUNTRIES, places._selection.bases[0].load_path],
            warm=False,
        ) as resolver,
    ):
        for name in names:
            for text in (name, name.upper()):
                result = resolver.resolve(text)
                assert {c.entity_id for c in result.candidates} == {
                    f"geo/{name}-geo.city",
                    f"geo/{name}-geo.admin2",
                }
        assert resolver.resolve_id("Moldva") == "country/MDA"


def test_a_shared_place_in_capitals_is_not_read_as_a_similar_region():
    rows = [
        {"id": kind, "name": "Amman", "kind": kind}
        for kind in ("geo.city", "geo.admin2")
    ]
    with (
        Resolver.from_records(
            rows,
            domain="geo",
            name="name",
            id="id",
            entity_type="kind",
            cache=False,
            warm=False,
        ) as places,
        Resolver.from_datapacks(
            datapack_paths=[
                _COUNTRIES,
                _COUNTRIES.with_name("regions"),
                places._selection.bases[0].load_path,
            ],
            warm=False,
        ) as resolver,
    ):
        assert resolver.resolve_id("AMMAN") == "geo/geo.city"
        assert [e.entity_id for e in resolver.parse("The Amman office")] == [
            "geo/geo.city"
        ]
        assert not resolver.parse("The AMMAN office").entities


def test_a_dropped_country_does_not_count_as_cut_off(bundled):
    suriname = Resolved(pack_id="geo", entity_id="country/SUR")
    case = Case("Guiana", expected=Ambiguous(includes=[suriname]))
    with pytest.raises(QualityError):
        Dataset(cases=[case]).evaluate(bundled).assert_passed()


def test_a_shared_name_is_not_corrected_to_a_country():
    rows = [{"id": i, "name": "CIRAD"} for i in ("a", "b")]
    with (
        Resolver.from_records(
            rows, domain="org", name="name", id="id", cache=False, warm=False
        ) as orgs,
        Resolver.from_datapacks(
            datapack_paths=[_COUNTRIES, orgs._selection.bases[0].load_path],
            warm=False,
        ) as resolver,
    ):
        result = resolver.resolve("CIRAD")
    assert result.match_tier is MatchTier.EXACT_NAME
    assert not result.is_spelling_correction
    assert not any(c.is_spelling_correction for c in result.candidates)


@pytest.mark.parametrize(
    ("text", "iso3"),
    [
        ("Russia", "RUS"),
        ("Bulgaria", "BGR"),
        ("Thailand", "THA"),
        ("Malta", "MLT"),
    ],
)
def test_country_wins_over_the_agency_named_after_it(bundled, text, iso3):
    result = bundled.resolve(text)
    assert result.entity_id == f"country/{iso3}"
    assert result.candidates[0].entity_id == f"country/{iso3}"
    assert result.candidates[-1].entity_id == f"org/oecd:agency:{iso3}:1"
    assert result.candidates[-1].pack_id == "org"


def test_code_match_lists_the_organizations_sharing_it(bundled):
    result = bundled.resolve("CAF", to=None)
    assert result.entity_id == "country/CAF"
    assert result.match_tier is MatchTier.EXACT_CODE
    others = [c for c in result.candidates if c.pack_id == "org"]
    assert others and all(c.match_tier is MatchTier.EXACT_NAME for c in others)


def test_country_is_routed_when_the_text_looks_like_an_acronym(bundled):
    assert bundled.resolve_id("G B") == "country/GBR"


def test_requested_type_limits_routing(bundled):
    # The French initials of the United States are "É.-U.".
    assert bundled.resolve_id("EU", context={"entity_types": {"geo.country"}}) is None
    result = bundled.resolve("CIRAD", context={"entity_types": {"geo.country"}})
    assert all(c.pack_id == "geo" for c in result.candidates)


@pytest.mark.parametrize(
    ("name", "one_letter", "two_letters"),
    [
        ("Norway", ("Nrway", "Norwaay", "Norwey"), ("Nrowayy", "Noerweay")),
        ("Mozambique", ("Mozambiqeu", "Mozambque"), ("Mzmbique", "Mozzambiquue")),
        ("World Bank", ("Wrold Bank", "World Baank"), ("Wrold Bnak", "Wooerld Bank")),
        ("Norfund", ("Nofund", "Norfuund", "Norfumd"), ("Norfnudd", "Noorfuund")),
    ],
)
def test_score_falls_with_every_wrong_letter(bundled, name, one_letter, two_letters):
    exact = bundled.resolve(name)
    groups = [
        [bundled.resolve(text) for text in texts] for texts in (one_letter, two_letters)
    ]
    for text, result in zip(
        (*one_letter, *two_letters), (*groups[0], *groups[1]), strict=True
    ):
        assert result.candidates[0].entity_id == exact.entity_id
        for match in (result, result.candidates[0]):
            assert match.match_tier is MatchTier.FUZZY
            assert match.is_spelling_correction
        assert result.entity_id == exact.entity_id, text
        assert result.reasons == (ReasonCode.FUZZY_MATCH,)
    one, two = ([r.score for r in group] for group in groups)
    assert exact.score > max(one)
    assert min(one) > max(two)


@pytest.mark.parametrize("domains", [["geo"], ["geo", "org"]])
@pytest.mark.parametrize(
    ("text", "country", "accepted"),
    [
        # One wrong letter, or two letters swapped.
        ("Cuab", "country/CUB", True),
        ("Kenia", "country/KEN", True),
        ("Kneya", "country/KEN", True),
        # Two need a longer name.
        ("Belatrsu", "country/BLR", True),
        ("Mozambqeu", "country/MOZ", True),
        ("Sri Lnkaa", "country/LKA", True),
        # A missing letter is a wrong one.
        ("Taiw", "country/TWN", False),
        ("Swed", "country/SWE", False),
        ("Hamas", "country/BHS", False),
        ("Moldov", "country/MDA", True),
        # Missing punctuation is not a wrong letter.
        ("Cte dIvoire", "country/CIV", True),
        # A missing accent is not a wrong letter: this swaps two of "norvège".
        ("Norvgee", "country/NOR", True),
        # A code, and full-text search of the typed words, are not corrections.
        ("CU", "country/CUB", True),
        ("the Chad", "country/TCD", True),
    ],
)
def test_correction_needs_enough_typed_letters(
    bundled, geo_only, domains, text, country, accepted
):
    resolver = geo_only if domains == ["geo"] else bundled
    result = resolver.resolve(text)
    assert result.candidates[0].entity_id == country
    [row] = resolver.bulk(values=[text]).to_list()
    for entity_id in (row and row.entity_id, resolver.to("iso3").resolve_id(text)):
        assert entity_id == (country if accepted else None)
    if accepted:
        assert result.entity_id == country
        return
    assert result.status is ResolutionStatus.NO_MATCH
    assert result.reasons == (ReasonCode.WEAK_SPELLING_CORRECTION,)
    assert result.entity_id is None
    assert result.candidates[0].is_spelling_correction


@pytest.mark.parametrize(
    "text",
    [
        "Acne",
        "Widgetorn",
        # Only the accents are missing, apart from the first letter.
        "Lodz Works",
    ],
)
def test_a_misspelt_name_of_the_caller_is_corrected(text):
    names = ["Acme", "Widgetron", "Łódź Works", "भारतीय"]
    rows = [{"id": str(i), "name": name} for i, name in enumerate(names)]
    with Resolver.from_records(rows, name="name", id="id", cache=False) as resolver:
        result = resolver.resolve(text)
    assert result.is_resolved
    assert result.candidates[0].is_spelling_correction
    assert result.reasons == (ReasonCode.FUZZY_MATCH,)


def test_a_word_of_most_own_names_does_not_speak_for_a_correction():
    villages = ["Siribo", "Sigor", "Sosia", "Gitumbi"]
    rows = [{"name": f"{village} Primary School"} for village in villages]
    with Resolver.from_records(rows, name="name", cache=False) as resolver:
        missing = resolver.resolve("Sotik Primary School")
        misspelt = resolver.resolve("Siribbo Primary School")
    assert missing.status is ResolutionStatus.NO_MATCH
    assert misspelt.is_resolved


def test_no_match_keeps_a_specific_reason(bundled):
    result = bundled.resolve("Swed", context={"country": "PER"})
    assert result.status is ResolutionStatus.NO_MATCH
    assert result.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)


@pytest.mark.parametrize(
    ("text", "country"),
    [
        ("Mali Republic", "country/MLI"),
        # Each of these is also one or two edits from a stored name.
        ("Wallis Futuna", "country/WLF"),
        ("Guinea Bissau", "country/GNB"),
        ("Burkina-Faso", "country/BFA"),
        ("Costa-Rica", "country/CRI"),
        ("Bosnia Herzegovina", "country/BIH"),
        ("Bolivia Plurinational", "country/BOL"),
    ],
)
def test_a_name_with_other_marks_or_fewer_words_is_not_a_correction(
    bundled, text, country
):
    result = bundled.resolve(text)
    assert result.entity_id == country
    assert result.match_tier in {MatchTier.EXACT_NAME, MatchTier.FTS}
    assert not result.is_spelling_correction


@pytest.mark.parametrize("text", ["Republic of Frnce", "South Afrca"])
def test_one_misspelt_word_makes_the_match_a_correction(bundled, text):
    result = bundled.resolve(text)
    assert result.is_resolved
    assert result.match_tier is MatchTier.FUZZY
    assert result.reasons == (ReasonCode.FUZZY_MATCH,)
    assert result.is_spelling_correction


@pytest.mark.parametrize(
    ("text", "corrected"),
    [
        ("Copper Finch", False),
        ("Copper-Finch", False),
        ("Finch Copper", False),
        ("Copper Fnch", True),
        ("Coper-Finch", True),
    ],
)
def test_custom_match_is_flagged_only_when_misspelt(text, corrected):
    with Resolver.from_records(
        [{"id": "1", "name": "Copper Finch"}], name="name", id="id", cache=False
    ) as resolver:
        result = resolver.resolve(text)
    assert result.is_resolved
    assert result.is_spelling_correction is corrected


def test_misspelt_region_in_capitals_resolves(bundled):
    # Capitals of 4 to 10 letters are treated as an acronym, which a region
    # matches only by name. One wrong letter does not change that.
    result = bundled.resolve("MELANSIA")
    assert result.entity_id == "m49/054"
    assert result.match_tier is MatchTier.FUZZY


def test_spelling_correction_flag_survives_copies_and_caches(bundled):
    first = bundled.resolve("Germny")
    cached = bundled.resolve("Germny")
    id_only = bundled._resolve_flow.decide(
        "Germny",
        normalized_domain=None,
        context=None,
        from_system=None,
        id_only=True,
    )
    assert id_only.candidates == ()
    for result in (first, cached, id_only, first.model_copy()):
        assert result.entity_id == "country/DEU"
        assert result.match_tier is MatchTier.FUZZY
        assert result.is_spelling_correction
    assert first.candidates[0].model_copy().is_spelling_correction
    assert first.to_dict()["is_spelling_correction"] is True


@pytest.mark.parametrize(
    ("text", "expected", "corrected"),
    [
        ("Botswana Republic of", "country/BWA", False),
        ("KoreaRepublic", "country/KOR", False),
        ("Republicof Haiti", "country/HTI", False),
        ("Republic fo Turkey", "country/TUR", True),
        ("Republic o Palau", "country/PLW", True),
        ("the Republic of raq", "country/IRQ", True),
        # "a." stands for "and", and "E." for "East".
        ("Trinidad a. Tobago", "country/TTO", False),
        ("E. Timor", "country/TLS", False),
        ("République de Corée", "country/KOR", False),
        # The realm has this name too.
        ("Kingdom of Denmark", "country/DNK", False),
        ("People's Republik of China", "country/CHN", False),
        # "Republic of" can stand before any country, and not behind it.
        ("Republic of Dominica", "country/DMA", False),
        ("Dominica Republic", "country/DOM", True),
        ("The Dominica Republic", "country/DOM", True),
        ("Dominica, Republic of", "country/DMA", False),
        ("Dominica (Republic)", "country/DMA", False),
        ("France, République", "country/FRA", False),
        ("Malta (Repubblica)", "country/MLT", False),
        ("Fiji Islands", "country/FJI", False),
        # What a table or a sentence adds to the name.
        ("France (country)", "country/FRA", False),
        ("Kenya 1", "country/KEN", False),
        ("China's", "country/CHN", False),
    ],
)
def test_a_slip_beside_the_name_of_a_country(bundled, text, expected, corrected):
    result = bundled.resolve(text)
    assert (result.entity_id, result.is_spelling_correction) == (expected, corrected)


@pytest.mark.parametrize(
    "text",
    [
        "Congo, Dme. Rep.",
        "Korea, Desm. Rep.",
        "Congo, De. Rep.",
        "Korea, D. Rep.",
        "D Rep Congo",
        "Rep. D. Congo",
        "Korea, Des. Rep.",
        "Korea (De)",
    ],
)
def test_a_cut_word_that_is_unclear_gives_neither_country(bundled, text):
    """ "Dme." is near "Dem." and no slip for an article that the name lacks."""
    assert bundled.resolve(text).status is ResolutionStatus.NO_MATCH


def test_a_letter_in_capitals_is_a_label_and_not_a_slip(bundled):
    assert bundled.resolve("Republic F Palau").entity_id is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [("Bresil", "country/BRA"), ("Republik Osterreich", "country/AUT")],
)
def test_country_typed_without_accents_is_a_correction(bundled, text, expected):
    result = bundled.resolve(text)
    assert (result.entity_id, result.is_spelling_correction) == (expected, True)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("The World Bank", "undata-geo/G00700300"),
        ("the EU", "EuropeanUnion"),
        ("Netherlands (the)", "country/NLD"),
        ("Korea (Republic of)", "country/KOR"),
        ("China, People's Republic of", "country/CHN"),
        ("Korea (Democratic People's Rep. of)", "country/PRK"),
        ("S. Korea", "country/KOR"),
        ("Lao P.D.R.", "country/LAO"),
        ("Saint Vincent & the Grenadines", "country/VCT"),
        ("Foreign, Commonwealth & Development Office", "org/oecd:agency:GBR:17"),
        ("Sweden.", "country/SWE"),
        ('"Sweden"', "country/SWE"),
        ("\u201cUkraine\u201d", "country/UKR"),
        ("'Vietnam'", "country/VNM"),
        ("\ufeffYemen", "country/YEM"),
        (
            "\uff37\uff4f\uff52\uff4c\uff44\u3000\uff22\uff41\uff4e\uff4b",
            "undata-geo/G00700300",
        ),
        ("Korea (Republic of).", "country/KOR"),
        ('"Sweden".', "country/SWE"),
        ("Kenya (1)", "country/KEN"),
        ("Sweden[a]", "country/SWE"),
        ("Netherlands (the) [1][2]", "country/NLD"),
        ("Malta (1, 2)", "country/MLT"),
        ("Cyprus (1)\u00a0\r\n", "country/CYP"),
        ('"Russia" (1).', "country/RUS"),
        ("\u202aSweden\u202c", "country/SWE"),
        # The org domain ignores these marks, and has an agency with this name.
        ('"Russia"', "country/RUS"),
        # Stored with full-width brackets.
        ("\u201c\u521a\u679c\uff08\u5e03\uff09\u201d", "country/COG"),
        ("\u521a\u679c\uff08\u5e03\uff09.", "country/COG"),
        # A single letter for a point of the compass, with or without its full stop.
        ("N Korea", "country/PRK"),
        ("N.Korea", "country/PRK"),
        ("W Sahara", "country/ESH"),
        # A first "S" can be Saint, and stays South where that is a name.
        ("S. Kitts & Nevis", "country/KNA"),
        ("S Lucia", "country/LCA"),
        ("S. Helena", "country/SHN"),
        ("S. Sudan", "country/SSD"),
        ("S Tome and Principe", "country/STP"),
        # "Southern" counts only when there is no "South".
        ("S. Africa", "country/ZAF"),
        ("S. Asia: low income", "undata-geo/G00158600"),
        ("S. Europe", "m49/039"),
        ("W. Asia", "m49/145"),
        # A word with its usual short form.
        ("Intl Monetary Fund", "org/oecd:provider:907"),
        ("Intl. Monetary Fund", "org/oecd:provider:907"),
        # "DR" is Doctor only where that gives a name.
        ("Dr Congo", "country/COD"),
        ("DR (Dominican Republic)", "country/DOM"),
        # Two countries have the short name, and one the full one.
        ("Congo (Republic of the Congo)", "country/COG"),
        # A name with its short name or its initials.
        ("U.S. Agency for International Development (USAID)", "org/oecd:agency:USA:1"),
        ("Banque africaine de d\u00e9veloppement (BAD)", "org/oecd:provider:913"),
        # "BM" is also the code of Bermuda.
        ("Banque mondiale (BM)", "undata-geo/G00700300"),
        # Two countries have the name, and one of them the code.
        ("Congo (COD)", "country/COD"),
        ("Congo (CGO)", "country/COG"),
        # "Sud" is South in "Sud Sudan", and this is the Olympic code.
        ("Sudan (SUD)", "country/SDN"),
        ("Sudan (SUD).", "country/SDN"),
        ("Niger (NIG)", "country/NER"),
        ("Thailand, TH", "country/THA"),
        # A name with the one of another time.
        ("Ceylon (now Sri Lanka)", "country/LKA"),
        ("Burma, now Myanmar", "country/MMR"),
        ("North Macedonia (formerly Macedonia)", "country/MKD"),
        ("la France", "country/FRA"),
        ("les \u00c9tats-Unis", "country/USA"),
        ("el Reino Unido", "country/GBR"),
        ("Kenya (le)", "country/KEN"),
        ("Allemagne (l\u2019)", "country/DEU"),
        # Without the label, the region of Oceania has the name too.
        ("Micronesia (country)", "country/FSM"),
        ("Mexico!", "country/MEX"),
    ],
)
def test_name_written_in_another_form_is_an_exact_match(bundled, text, expected):
    result = bundled.resolve(text)
    assert result.entity_id == expected
    assert result.match_tier is MatchTier.EXACT_NAME
    assert not result.is_spelling_correction


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # An agency has the name of the country as part of its own.
        ("Egypt*", "country/EGY"),
        ("Peru*", "country/PER"),
        ("South Korea*", "country/KOR"),
        ("Egypt\u00b9", "country/EGY"),
        ("Kenya (the) *", "country/KEN"),
        # Both Congos have the name, with the mark and without it.
        ("Congo (the) *", None),
        ("Republic of Slovakia.", "country/SVK"),
        ("Republic of Slovakia (a)", "country/SVK"),
        ("Republic of Iran.", "country/IRN"),
        ("\u53f0\u6e7e\u00b9", "country/TWN"),
        # Enough of the name of a company
        ("Cummins (1)", "figi/BBG001S5Q9M3"),
        ("Cummins [a]", "figi/BBG001S5Q9M3"),
        # "The" makes an ordinary word more likely
        ("The Cook", None),
        ("Ceylon (now Kenya)", None),
        # "SU" is no slip for the "Sud" of "Sud Sudan".
        ("Sudan (SU)", None),
        ("SUDAN (SU)", None),
        ("sudan, su", None),
        # Without the mark, this is the code of Colombia.
        ("CO\u00b2", None),
    ],
)
def test_a_name_is_found_behind_a_mark_at_the_end(bundled, text, expected):
    result = bundled.resolve(text)
    assert (result.entity_id, result.query_text) == (expected, text)
    assert bundled.bulk([text])[0].entity_id == expected
    card = result.explain()
    assert (card.entity_id, card.query_text) == (expected, text)


@pytest.mark.parametrize("text", ["Kenya*", "Republic of Slovakia.", "Middle East*"])
def test_explain_agrees_on_a_marked_name_with_match_rules(bundled, text):
    for rules in ({"min_tier": "exact"}, {"prefer_types": "geo.region"}):
        result = bundled.resolve(text, **rules)
        assert result.explain().query_text == text


def test_snap_reads_a_mark_at_the_end_as_typed(bundled):
    names = ["Ethiopia", "Netherlands", "Ukraine"]
    assert bundled.snap(query="Ukr.", candidates=names) == "Ukraine"
    assert bundled.snap(query="Neth.", candidates=names) is None
    slovakia = ["country/SVK", "country/EGY"]
    for text in ("Republic of Slovakia (a)", "Republic of Slovakia *"):
        assert bundled.snap(query=text, candidates=slovakia) == "country/SVK"


@pytest.mark.parametrize("text", ["France (1)", "fran (1)"])
def test_suggest_reads_a_name_before_a_footnote_mark(bundled, text):
    assert bundled.suggest(text)[0].entity_id == "country/FRA"
    assert bundled.suggest("CO\u00b2") == []


def test_suggest_keeps_the_mark_of_a_record_of_the_caller():
    names = ["Orange (1)", "Orange (2)", "Orangerie"]
    with Resolver.from_records([{"n": n} for n in names], name="n", cache=False) as own:
        for text in ("Orange (2)", "Ornge (2)"):
            assert own.suggest(text)[0].display == "Orange (2)"


def test_brackets_that_hold_something_else_stay(bundled):
    texts = ("Kenya (2019)", "Kenya (KE2)", "Hepatitis (B)", "(1)")
    others = ("World Bank (Kenya)", "Commission europ\u00e9enne (FR)", "Kenya - Uganda")
    for text in texts + others:
        result = bundled.resolve(text)
        exact = result.is_resolved and result.match_tier is MatchTier.EXACT_NAME
        assert not exact, text


def test_own_records_keep_a_number_in_brackets() -> None:
    names = [{"name": "Kitale Clinic"}, {"name": "Voi Clinic (2)"}, {"name": "Kenya"}]
    names += [{"name": "\uff3auri Depot"}, {"name": "Georgia (1)"}]
    with (
        Resolver.lite() as base,
        base.augment(
            names, link_on=["name"], on_miss="mint", add_aliases="name", cache=False
        ) as own,
    ):
        for text in ("Kitale Clinic (2)", "Zuri Depot (2)"):
            assert own.resolve(text).status is ResolutionStatus.NO_MATCH
        assert own.resolve("Voi Clinic (2)").match_tier is MatchTier.EXACT_NAME
        for text in ("Georgia (1)", "Georgia (1)."):
            assert own.resolve(text, to="name") == "Georgia (1)"
        # A name that the rows add to a bundled record does not make it their own.
        assert own.resolve("Kenya (2)").entity_id == "country/KEN"


def test_quotation_marks_and_full_width_letters_do_not_hide_a_code(bundled):
    texts = ['"KEN"', "\ufeffKEN", "\uff2b\uff25\uff2e"]
    assert bundled.bulk(texts, to="iso3") == ["KEN"] * 3
    assert bundled.bulk(texts, to="iso3", from_system="iso3") == ["KEN"] * 3
    # "AU" is also a name of the African Union.
    texts = ["KE.", "AU.", '"AUS"', "AUS."]
    assert bundled.bulk(texts, to="iso3") == ["KEN", *["AUS"] * 3]
    assert bundled.resolve_id("KEN.", from_system="iso3") == "country/KEN"
    blocked = bundled.resolve('"None"').reasons
    assert blocked == (ReasonCode.SENTINEL_BLOCKED,)
    assert bundled.snap(query='"Kenya"', candidates=["Uganda", "Kenya"]) == "Kenya"


@pytest.mark.parametrize("text", ['"Sweden"', "\ufeffSweden", "Sweden."])
def test_a_correction_applies_to_quoted_text(text):
    with Resolver.auto(capabilities=[Corrections({"Sweden": "country/NOR"})]) as own:
        assert own.resolve_id(text) == "country/NOR"
    rows = {text: "country/NOR", "Sweden": "country/SWE", "No.": Reject("a number")}
    with Resolver.auto(capabilities=[Corrections(rows)]) as own:
        assert own.resolve_id(text) == "country/NOR"
        assert own.resolve_id("Sweden") == "country/SWE"
        # The row for "No." is not about the code.
        assert own.resolve_id("NO") == "country/NOR"


def test_a_code_stored_with_a_mark_is_found_as_stored():
    codes = ["\ufeffAC-01", '"BC-02"', "\uff23-03", "DC-04."]
    records = [{"id": c, "name": f"Clinic {c}", "code": c} for c in codes]
    with Resolver.from_records(
        records, name="name", id="id", codes=["code"], cache=False
    ) as own:
        assert [own.resolve(c).match_tier for c in codes] == ["exact_code"] * 4


# The org domain ignores quotation marks in names, so there both records match.
@pytest.mark.parametrize("domain", ["custom", "geo"])
def test_a_name_stored_with_quotation_marks_keeps_them(domain):
    with Resolver.from_records(
        [
            {"id": "a", "name": '"Hope"'},
            {"id": "b", "name": "Hope"},
            {"id": "c", "name": "Acme Co"},
            {"id": "d", "name": "Acme Co."},
        ],
        name="name",
        id="id",
        domain=domain,
        cache=False,
    ) as own:
        assert own.resolve('"Hope"').entity_id == f"{domain}/a"
        plain = own.resolve("Acme Co.")
        assert own.resolve('"Acme Co."').entity_id == plain.entity_id
        assert own.resolve("\ufeffAcme Co.").entity_id == plain.entity_id


@pytest.mark.parametrize("domain", ["custom", "org"])
def test_a_full_name_wins_over_a_longer_one(domain):
    names = ["Kitale Dispensary", "Kitale Dispensary II", "Moi Clinic", "Moi Clinic"]
    records = [{"id": str(n), "name": name} for n, name in enumerate(names)]
    with Resolver.from_records(
        records, name="name", id="id", domain=domain, cache=False
    ) as own:
        assert own.resolve_id("Kitale Dispensary") == f"{domain}/0"
        assert own.bulk(["Kitale Dispensary 2"], to="name") == ["Kitale Dispensary II"]
        assert own.resolve("Moi Clinic").is_ambiguous


@pytest.mark.parametrize("domain", ["custom", "org", "geo"])
def test_a_number_finds_the_name_with_its_numeral(domain):
    names = [
        *("Mandera Hospital V", "St. Luke's Mandera Hospital No. 5", "Phase 2"),
        *("Phase II Block 4", "Phase III Block 4", "Stage 3, Nairobi", "Clinic AI"),
    ]
    records = [{"id": str(n), "name": name} for n, name in enumerate(names)]
    with Resolver.from_records(
        records, name="name", id="id", domain=domain, cache=False
    ) as own:
        assert own.resolve_id("Mandera Hospital 5") == f"{domain}/0"
        assert own.resolve_id("phase ii.") == f"{domain}/2"
        for text in ("Phase 2 Block 4", "Phase II Block IV", "Phase 2 Block IV"):
            assert own.resolve(text).match_tier == "exact_name"
            assert own.resolve_id(text) == f"{domain}/3"
        assert own.resolve("Stage III, Nairobi").match_tier == "exact_name"
        assert not own.resolve("Phase IV").is_resolved
        assert own.resolve("Clinic A1").match_tier != "exact_name"


def test_entity_finds_a_name_with_a_slash_and_no_similar_id(bundled):
    assert bundled.entity("MINEFI/NATEXIS").entity_id == "org/oecd:agency:FRA:2"
    for text in ("MINEFI/NATEXI", "country/USB", "country/XYZ"):
        assert bundled.entity(text) is None


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Congo", "Congo (the)"),
        ("Department of Finance", "the Department of Finance"),
    ],
)
def test_another_form_of_a_shared_name_is_ambiguous(bundled, name, text):
    shared, result = bundled.resolve(name), bundled.resolve(text)
    assert shared.is_ambiguous and result.is_ambiguous
    assert [c.entity_id for c in result.candidates] == [
        c.entity_id for c in shared.candidates
    ]


@pytest.mark.parametrize("domain", ["custom", "org", "geo"])
def test_every_reading_keeps_the_records_that_share_it(domain):
    names = ["South Works", "South Works", "São Works", "Saint Works", "St. Works"]
    names += ["Southern Works", "North Tech IS"]
    records = [{"id": str(key), "name": name} for key, name in enumerate(names)]
    with Resolver.from_records(
        records, name="name", id="id", domain=domain, cache=False
    ) as own:
        result = own.resolve("S. Works")
        assert own.resolve("N. Tech IS", to="name") == "North Tech IS"
    assert result.is_ambiguous
    assert {c.match_tier for c in result.candidates} == {MatchTier.EXACT_NAME}
    assert {c.entity_id for c in result.candidates} == {
        f"{domain}/{n}" for n in range(5)
    }


def test_an_acronym_behind_an_article_is_not_only_a_code(bundled):
    assert bundled.resolve_id("CAF") == "country/CAF"
    assert bundled.resolve_id("the CAF") == "org/oecd:provider:1015"
    # A code goes before a name, and "the EC" is no code.
    ecuador = bundled.resolve("EC")
    assert ecuador.entity_id == "country/ECU"
    assert bundled.resolve_id("the EC") == "EuropeanUnion"


@pytest.mark.parametrize(
    "text",
    [
        "(the)",
        ", the",
        "the who",
        "la mode",
        "Texas (country)",
    ],
)
def test_an_ordinary_word_behind_an_article_is_no_name(bundled, text):
    assert bundled.resolve(text).status == "no_match"


def test_blocked_text_is_no_name_in_another_form():
    blocklist = SentinelBlocklist(extra={"World Bank"})
    with Resolver.auto(sentinel_blocklist=blocklist, warm=False) as resolver:
        for form in ("The {}", "({})", "{}*", "{} (1)", "- {}", "[the {}]"):
            text = form.format("World Bank")
            assert resolver.resolve(text).reasons == (ReasonCode.SENTINEL_BLOCKED,)
        # pandas writes a missing value like this. "NA" is the code of Namibia.
        assert resolver.resolve_id("<NA>") is None
        assert resolver.snap(query="<NA>", candidates=["country/NAM"]) is None


def test_own_records_with_marks_around_a_default_entry_are_found():
    rows = [
        {"name": "Other (1)", "code": "-999", "aka": "The Others"},
        {"name": "Test", "code": "TEST", "aka": "Lab"},
        {"name": "Bench", "code": "TEST-", "aka": "TBD (1)"},
    ]
    options = {"codes": ["code"], "aliases": ["aka"], "cache": False}
    with Resolver.from_records(rows, name="name", **options) as own:
        for row in rows:
            for text in row.values():
                assert own.resolve(text, to="name") == row["name"]
        assert own.parse("We saw Other (1) here.").entities


def test_a_blocklist_class_decides_what_is_blocked():
    class NoCapitals(SentinelBlocklist):
        def is_blocked(self, text):
            return text.strip() == "chad"

    with Resolver.auto(sentinel_blocklist=NoCapitals(), warm=False) as resolver:
        for text in ("chad", "(chad)"):
            reasons = resolver.resolve(text).reasons
            assert reasons == (ReasonCode.SENTINEL_BLOCKED,)
        assert resolver.resolve_id("Chad") == "country/TCD"


def test_an_entry_covers_marks_but_no_other_word():
    blocklist = SentinelBlocklist(extra={"Cote", "C"})
    with Resolver.auto(sentinel_blocklist=blocklist, warm=False) as resolver:
        for text in ("Cote\u0301", "C++", "C#"):
            assert ReasonCode.SENTINEL_BLOCKED not in resolver.resolve(text).reasons


@pytest.mark.parametrize("domain", ["custom", "org", "geo"])
def test_the_closest_form_of_a_name_wins(domain):
    names = {
        "a": "The Bridge",
        "b": "Bridge",
        "c": "Q.B. Trading",
        "d": "Smith and Sons",
        "e": "Smith & Sons",
        "f": "Smith & Sons",
    }
    records = [{"id": key, "name": name} for key, name in names.items()]
    with Resolver.from_records(
        records, name="name", id="id", domain=domain, cache=False
    ) as own:
        assert own.resolve_id("Bridge, The") == f"{domain}/a"
        assert own.resolve_id("Q. B. Trading") == f"{domain}/c"
        # The other form belongs to one record, and the text as typed to two.
        assert own.resolve("Smith & Sons").is_ambiguous


@pytest.mark.parametrize("domain", ["custom", "org"])
@pytest.mark.parametrize(
    ("text", "expected", "corrected"),
    [
        ("Children's Aid", "b", False),
        ("Rhône-Alpes Fund", "c", False),
        ("Cafe Bonn", "d", True),
        # The text as typed is the code of another record.
        ("Lodz", "f", False),
    ],
)
def test_own_name_is_found_without_its_accents_and_punctuation(
    domain, text, expected, corrected
):
    records = [
        {"id": "b", "name": "Children\u2019s Aid"},
        {"id": "c", "name": "Rhône\u2013Alpes Fund"},
        {"id": "d", "name": "Café Bonn"},
        {"id": "e", "name": "Łódź"},
        {"id": "f", "name": "Works", "code": "LODZ"},
        {"id": "g", "name": "Cafe Bonn GmbH"},
    ]
    with Resolver.from_records(
        records, name="name", id="id", codes=["code"], domain=domain, cache=False
    ) as own:
        result = own.resolve(text)
    assert result.entity_id == f"{domain}/{expected}"
    assert result.match_tier is (
        MatchTier.EXACT_CODE
        if expected == "f"
        else MatchTier.FUZZY
        if corrected
        else MatchTier.EXACT_NAME
    )
    assert result.is_spelling_correction is corrected


def test_stored_name_of_another_domain_wins_over_an_unaccented_one(custom):
    assert custom.resolve_id("Republique tcheque") == "org/mine/4"
    assert custom.resolve_id("République tchèque") == "country/CZE"


def test_literal_match_is_not_a_spelling_correction(bundled):
    result = bundled.resolve("Germany")
    assert not result.is_spelling_correction
    assert not result.candidates[0].is_spelling_correction


def test_search_hits_carry_the_flag(bundled):
    hits = bundled.diagnostics.search("Germny")
    assert hits[0].entity_id == "country/DEU"
    assert hits[0].is_spelling_correction
    assert hits[0].match_tier is MatchTier.FUZZY


def _break(monkeypatch, resolver, domain, fault):
    def fail(*args, **kwargs):
        raise fault

    store = resolver._runner._stores[domain]
    monkeypatch.setattr(store, "name_source", None)  # no index from an earlier run
    monkeypatch.setattr(store, "all_entity_ids", fail)


def test_a_failing_domain_stops_only_the_answers_that_it_could_hold(monkeypatch):
    fault = OSError("disk")
    with Resolver.auto(warm=False) as resolver:
        _break(monkeypatch, resolver, "org", fault)
        found = resolver.resolve("Burkina Faso")
        assert found.entity_id == "country/BFA"
        assert "org" in dict(found._pack_failures)

        text = "Norfund"
        result = resolver.resolve(text)
        assert result.status is ResolutionStatus.ERROR
        assert result.reasons == (ReasonCode.INTERNAL_ERROR,)
        assert pickle.loads(pickle.dumps(result)) == result
        for lookup in (
            lambda: resolver.resolve_id(text),
            lambda: resolver.resolve(text, to="name"),
            lambda: resolver.bulk(values=[text], to="name"),
        ):
            with pytest.raises(ResolutionError) as raised:
                lookup()
            assert raised.value.__cause__ is fault
        assert resolver.bulk(values=[text], to="name", on_error="null") == [None]
        assert resolver.bulk(values=[text], to="name", on_error="keep") == [text]


@pytest.mark.parametrize("broken", ["geo", "org"])
def test_failing_domain_matters_only_if_it_can_hold_the_type(broken, monkeypatch):
    typed = {"entity_types": ["geo.country"]}
    with Resolver.from_modules(
        module_ids=["geo.countries", "org.institutions"],
        warm=False,
    ) as resolver:
        _break(monkeypatch, resolver, broken, OSError("disk"))
        for text, status in (
            ("France", ResolutionStatus.RESOLVED),
            ("Zzyzx", ResolutionStatus.NO_MATCH),
        ):
            result = resolver.resolve(text, domain=["geo", "org"], context=typed)
            assert result.status is (
                status if broken == "org" else ResolutionStatus.ERROR
            )


def test_failing_custom_domain_can_hold_any_type(monkeypatch):
    with (
        Resolver.from_records(
            [{"id": "x1", "name": "Franceville"}],
            name="name",
            id="id",
            entity_type=EntityType("geo.country"),
            cache=False,
            warm=False,
        ) as records,
        Resolver.from_datapacks(
            datapack_paths=[_COUNTRIES, records._selection.bases[0].load_path],
            warm=False,
        ) as resolver,
    ):
        _break(monkeypatch, resolver, "custom", OSError("disk"))
        result = resolver.resolve(
            "Franceville", context={"entity_types": ["geo.country"]}
        )
        assert result.status is ResolutionStatus.ERROR


def test_error_result_does_not_keep_the_resolver_alive(monkeypatch):
    def fail(*args, **kwargs):
        try:
            try:
                raise ValueError("page")
            except ValueError:
                raise OSError("disk")  # noqa: B904 (the implicit chain is under test)
        except OSError as inner:
            outer = sqlite3.DatabaseError("read")
            inner.__cause__ = outer  # A cycle must not hang the call.
            raise outer from inner

    resolver = Resolver.from_records(
        [{"name": "Copper Finch"}], name="name", warm=False
    )
    # The records that pytest keeps of the log hold the traceback.
    logging.disable()
    with monkeypatch.context() as patch:
        patch.setattr(SQLiteEntityStore, "all_entity_ids", fail)
        try:
            raise KeyError("caller")
        except KeyError as handled:
            result = resolver.resolve("Copper Finch")
            assert handled.__traceback__ is not None
    logging.disable(logging.NOTSET)
    assert result.status is ResolutionStatus.ERROR
    resolver.close()
    alive = weakref.ref(resolver)
    del resolver
    gc.collect()
    assert alive() is None


@pytest.mark.parametrize("domain", ["org", "custom"])
def test_own_codes_with_punctuation_match_as_written(domain):
    codes = ["KE/NGO/10007", "SP.POP.TOTL", "AB C-9", "1.1", "11"]
    rows = [{"name": f"Record {n}", "code": code} for n, code in enumerate(codes)]
    with Resolver.from_records(
        rows, name="name", codes=["code"], domain=domain, cache=False, warm=False
    ) as own:
        texts = [*codes, "ke/ngo/10007"]
        assert list(own.bulk(texts, to="code")) == [*codes, codes[0]]
        for text in ("KE/NGO/10008", "KE NGO 10007"):
            assert own.resolve_id(text) is None


@pytest.mark.parametrize("domain", ["answers", "org", "geo"])
def test_own_records_are_found_by_a_blocked_name(domain):
    names = ["None", "Other", "Not applicable", "Unknown", "Kisumu Clinic"]
    source = RecordSource("own", name="name", aliases="alias", domain=domain)
    # Bundled agencies are called "Other" too.
    spec = ResolverSpec(
        sources=[Modules(["org.governments", "geo.countries"]), source], warm=False
    )
    rows = [{"name": name, "alias": "n/a"} for name in names]
    with Resolver.from_spec(spec, inputs={"own": rows}) as resolver:
        texts = [*names, " OTHER ", "other."]
        for text, name in zip(texts, [*names, "Other", "Other"], strict=True):
            assert resolver.resolve(text).name == name
        assert list(resolver.bulk(texts, to="name")) == [*names, "Other", "Other"]
        missing = ["n/a", "misc", None, float("nan")]
        found = resolver.bulk(missing, to="name", on_no_match="null")
        assert list(found) == [None] * 4
        assert resolver.snap(query="others", candidates=["Other", "None"]) is None

        # In running text these are ordinary words, whoever else is asked.
        prose = "None of the funds went to Kisumu Clinic. Other donors were late."
        corrections = Corrections({"Zork": Reject("no place")})
        both = resolver.variant(capabilities=[*resolver.capabilities, corrections])
        with both:
            assert both.resolve("Other").name == "Other"
            for one in (resolver, both):
                linked = [entity.surface for entity in one.parse(prose).entities]
                assert linked == ["Kisumu Clinic"]


_E_ACUTE = "e\N{COMBINING ACUTE ACCENT}"


@pytest.mark.parametrize(
    ("name", "written"),
    [
        ("Small Island Developing States", "Small  Island\tDeveloping States "),
        (
            "Small Island Developing States",
            "Small\N{NO-BREAK SPACE}Island Developing States",
        ),
        ("République dominicaine", f"R{_E_ACUTE}publique dominicaine"),
        ("アジア", "アシ\N{COMBINING KATAKANA-HIRAGANA VOICED SOUND MARK}ア"),
        ("Guinea-Bissau", "Guinea\N{EN DASH}Bissau"),
        ("Guinea-Bissau", "Guinea\N{MINUS SIGN}Bissau"),
        (
            "Organization for Security and Co-operation in Europe",
            "Organization for Security and Co\N{NON-BREAKING HYPHEN}operation in Europe",
        ),
        ("EC", "EC."),
        ("US of A", "US  of A"),
        ("US of A", "U.S. of A."),
    ],
)
def test_a_name_in_other_characters_is_the_same_name(bundled, name, written):
    expected, found = bundled.resolve(name), bundled.resolve(written)
    assert expected.is_resolved
    assert expected.match_tier in ("exact_name", "exact_code")
    assert (found.entity_id, found.match_tier, found.score) == (
        expected.entity_id,
        expected.match_tier,
        expected.score,
    )
    assert [c.entity_id for c in found.candidates] == [
        c.entity_id for c in expected.candidates
    ]


def test_a_name_comes_before_a_longer_one_without_its_bracket(bundled):
    # The UN Statistics Division has "Small Island Developing States (SIDS)".
    text = "Small Island Developing States"
    assert bundled.resolve_id(text) == "groups/UN.SIDS"


@pytest.mark.parametrize("text", ["UN agencies in Kenya", "Georgia (US)"])
def test_a_name_inside_a_refused_text_is_no_exact_name(bundled, text):
    result = bundled.resolve(text)
    assert not result.is_resolved
    assert result.match_tier == "fts"
    scores = [candidate.score for candidate in result.candidates]
    assert scores == sorted(scores, reverse=True)
    assert scores[0] < 0.95


@pytest.mark.parametrize(
    "names",
    [
        ("Yahoo!", "Yahoo"),
        ("Acme Inc", "Acme Inc."),
        ("Zone A-B", "Zone A\N{EN DASH}B"),
        ("Café", f"Caf{_E_ACUTE}"),
    ],
)
def test_records_that_differ_in_a_mark_are_found_as_written(names):
    with Resolver.from_records([{"n": n} for n in names], name="n") as own:
        found = [own.resolve_id(name) for name in names]
    assert found == ["custom/0", "custom/1"]


def test_shipped_names_that_differ_in_a_mark_are_the_same_name(monkeypatch):
    """The mark says which source a name is from, and not which place is meant."""
    names = ("Ma\N{RIGHT SINGLE QUOTATION MARK}ai", "Ma'ai")
    with Resolver.from_records(
        [{"name": name} for name in names],
        domain="geo",
        name="name",
        entity_type="geo.city",
        cache=False,
        warm=False,
    ) as places:
        pack = places._selection.bases[0].load_path
        module = json.loads((pack / "metadata.json").read_bytes())["module_id"]
        digest = sha256_file(pack / "entities.sqlite")
        monkeypatch.setattr(
            module_registry, "get_pinned_digests", lambda: {module: digest}
        )
        with Resolver.from_datapacks(datapack_paths=[pack], warm=False) as shipped:
            for name in names:
                result = shipped.resolve(name)
                assert result.is_ambiguous
                assert len(result.candidates) == 2


def test_initials_stand_for_enough_words_of_a_name():
    name = (
        "more advanced developing countries and territories, unallocated by country"
        " (DAC)"
    )
    records = [
        {"id": "1", "name": name},
        {"id": "2", "name": "Office of Ocean and Coast Labour (OOL)"},
    ]
    with Resolver.from_records(records, name="name", id="id") as own:
        assert own.resolve_id("DAC") is None
        assert own.resolve_id("OOL") == "custom/2"
