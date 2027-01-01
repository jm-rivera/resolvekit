"""Dotted abbreviations and mixed-case names through the full Resolver.

Null markers stay blocked. With only the bundled packs, a bare acronym such as
"NASA" does not resolve to an admin area.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from resolvekit import Resolver


@pytest.fixture(scope="module")
def resolver() -> Resolver:
    return Resolver.auto()


@pytest.mark.parametrize(
    "query,expected",
    [
        ("U.S.A.", "country/USA"),
        ("U.S.A", "country/USA"),
        ("U.K.", "country/GBR"),
        ("u.k.", "country/GBR"),
        ("e.u.", "EuropeanUnion"),
    ],
)
def test_dotted_abbreviation_resolves(resolver, query, expected):
    result = resolver.resolve(query)
    assert result.status.value == "resolved", f"{query!r} -> {result.status.value}"
    assert result.candidates[0].entity_id == expected


def test_dotted_dc_is_no_organization(resolver):
    assert resolver.resolve("D.C.").entity_id is None


@pytest.mark.requires_remote_data
def test_dotted_dc_resolves_to_washington_dc():
    """With the first admin tier loaded, 'D.C.' resolves to Washington, D.C."""
    with Resolver.from_modules(module_ids=["geo.countries", "geo.admin1"]) as resolver:
        result = resolver.resolve("D.C.")
    assert result.candidates
    assert result.candidates[0].entity_id == "geoId/11001"


@pytest.mark.parametrize("query", ["#N/A", "N/A", "--", "?", "N.A.", "NA", "NULL"])
def test_null_markers_still_blocked(resolver, query):
    result = resolver.resolve(query)
    assert result.status.value != "resolved", (
        f"{query!r} resolved to "
        f"{result.candidates[0].entity_id if result.candidates else None}"
    )


# Mixed-case country names resolve like their standard casings.
@pytest.mark.parametrize(
    "query,expected",
    [
        ("fRaNcE", "country/FRA"),
        ("CHIna", "country/CHN"),
        ("SUDan", "country/SDN"),
        ("France", "country/FRA"),
        ("FRANCE", "country/FRA"),
        ("france", "country/FRA"),
    ],
)
def test_mixed_case_name_resolves(resolver, query, expected):
    result = resolver.resolve(query)
    assert result.status.value == "resolved", f"{query!r} -> {result.status.value}"
    assert result.candidates[0].entity_id == expected


# With only the bundled packs, a bare uppercase acronym must not resolve to an
# admin area. With city data, SWIFT is the town of that name.
@pytest.mark.parametrize("query", ["NASA", "SWIFT", "EMEA"])
def test_bare_acronym_does_not_leak_geo_admin(resolver, query):
    result = resolver.resolve(query)
    top = result.candidates[0].entity_id if result.candidates else None
    if top is not None and top.startswith(("geoId/", "nuts/", "wikidataId/")):
        # An admin or city candidate must not be accepted.
        assert result.status.value != "resolved", f"{query!r} leaked geo {top}"


# Places loaded beside organizations: names in capitals match as in title case.
_PLACES = [
    ("denver", "Denver", "geo.city"),
    ("nyc", "New York", "geo.city"),
    ("york", "York", "geo.city"),
    ("swift", "Swift", "geo.city"),
    ("lodz", "Łódź", "geo.city"),
    ("taos1", "Taos", "geo.city"),
    ("taos2", "Taos", "geo.city"),
    # The inexact rival must score as it does in title case.
    ("cisco1", "Cisco", "geo.city"),
    ("cisco2", "Cisco", "geo.city"),
    ("ciscobay", "Cisco Bay", "geo.city"),
    ("nasa", "Naşa", "geo.admin2"),
    ("emea", "Emea", "geo.admin4"),
    ("karachi", "Karachi", "geo.admin4"),
    ("mena", "MENA", "geo.region"),
    ("menatown", "Mena", "geo.city"),
    ("irena", "Irena", "geo.city"),
    ("desa", "Desa", "geo.city"),
    ("denvera", "Denvera", "geo.admin1"),
    ("ostra", "Ostra", "geo.city"),
    ("orsk1", "Orsk", "geo.city"),
    ("orsk2", "Orsk", "geo.city"),
    ("pine1", "Pine", "geo.city"),
    ("pine2", "Pine", "geo.city"),
    ("usa", "United States", "geo.country"),
    ("fra", "France", "geo.country"),
    ("georgia", "Georgia", "geo.country"),
    ("georgia-us", "Georgia", "geo.admin1"),
    ("cambray", "Cambray", "geo.city"),
    ("cambrai", "Cambrai", "geo.city"),
    ("saopaulo", "São Paulo", "geo.city"),
    ("village", "Sao Paulo", "geo.city"),
    ("basel", "Basel", "geo.city"),
    ("bale", "Bale", "geo.city"),
    ("texas", "Texas", "geo.admin1"),
    ("sanantonio", "San Antonio", "geo.city"),
    ("sanantoniotexas", "San Antonio Texas", "geo.city"),
    ("dubai", "Dubai", "geo.city"),
    ("dubairegion", "Dubai", "geo.region"),
    ("house", "House", "geo.city"),
    ("english", "English", "geo.city"),
    ("nice", "Nice", "geo.city"),
    ("goma", "Goma", "geo.city"),
    ("norway", "Norway", "geo.country"),
    ("norwaytown", "Norway", "geo.city"),
    ("district", "1", "geo.admin2"),
    ("quebec", "Québec", "geo.admin1"),
    ("montreal", "Montréal", "geo.city"),
    ("quezon", "QC", "geo.city"),
    ("vancouver", "Vancouver", "geo.city"),
    ("bc", "BC", "geo.admin1"),
]
_ISO2 = {"usa": "US", "fra": "FR", "georgia": "GE", "quebec": "CA-QC"}
_WITHIN = {
    "georgia-us": "geo/usa",
    "cambray": "geo/usa",
    "cambrai": "geo/fra",
    "sanantonio": "geo/texas",
    "dubai": "country/ARE",
    "dubairegion": "country/ARE",
    "house": "geo/texas",
    "montreal": "geo/quebec",
    "vancouver": "geo/bc",
}
# Strong enough to beat a region or tie with an organization of the same name.
_LARGE_TOWNS = {
    *("menatown", "irena", "desa", "orsk1", "orsk2", "karachi"),
    *("saopaulo", "sanantonio", "dubai", "basel", "nice"),
}
_PROMINENCE = {
    **dict.fromkeys(("village", "sanantoniotexas", "bale"), 0.1),
    "goma": 0.166,  # as in the module of cities
    **dict.fromkeys(_LARGE_TOWNS, 1.0),
}
_ORGS = [
    ("irena", "IRENA"),
    ("desa1", "DESA"),
    ("desa2", "DESA"),
    ("press", "New York Press"),
    ("fund", "Denver Fund"),
    ("halo", "HALO"),
    ("orsk", "ORSK"),
    ("relief", "World Relief Office"),
    ("trees", "World Forest Office"),
    ("friends", "Republic of France Group"),
]
# An acronym matches at a weaker tier than a name.
_ACRONYMS = {"relief": "OSTRA", "trees": "PINE"}


@pytest.fixture(scope="module")
def paths() -> Iterator[dict[str, str]]:
    with (
        Resolver.from_records(
            [
                {
                    "id": i,
                    "name": name,
                    "type": kind,
                    "alias": "Bâle" if i == "basel" else None,
                    "prominence": _PROMINENCE.get(i, 0.0),
                    "iso2": _ISO2.get(i),
                }
                for i, name, kind in _PLACES
            ],
            domain="geo",
            attrs=["prominence"],
            codes=["iso2"],
            id="id",
            name="name",
            aliases="alias",
            entity_type="type",
            cache=False,
            warm=False,
        ) as geo,
        Resolver.from_records(
            [{"id": i, "name": name, "acronym": _ACRONYMS.get(i)} for i, name in _ORGS],
            domain="org",
            id="id",
            name="name",
            aliases="acronym",
            cache=False,
            warm=False,
        ) as org,
    ):
        paths = {
            "geo": geo._selection.bases[0].load_path,
            "org": org._selection.bases[0].load_path,
        }
        # Records have no column for containment or for the kind of a name.
        with (
            closing(sqlite3.connect(Path(paths["geo"]) / "entities.sqlite")) as store,
            store,
        ):
            store.executemany(
                "INSERT INTO relations (entity_id, relation_type, target_id) "
                "VALUES (?, 'contained_in', ?)",
                [(f"geo/{i}", parent) for i, parent in _WITHIN.items()],
            )
        with (
            closing(sqlite3.connect(Path(paths["org"]) / "entities.sqlite")) as store,
            store,
        ):
            store.execute(
                "UPDATE names SET name_kind = 'acronym' WHERE name_kind = 'alias'"
            )
        # Only resolvekit's own data ranks places by prominence.
        metadata = Path(paths["geo"]) / "metadata.json"
        metadata.write_text(
            json.dumps(json.loads(metadata.read_bytes()) | {"shipped": True}),
            encoding="utf-8",
        )
        yield paths


@pytest.fixture(scope="module", params=[("geo",), ("geo", "org")], ids="+".join)
def places(paths, request) -> Iterator[Resolver]:
    selected = [paths[domain] for domain in request.param]
    with Resolver.from_datapacks(datapack_paths=selected, warm=False) as resolver:
        yield resolver


@pytest.fixture(scope="module")
def with_orgs(paths) -> Iterator[Resolver]:
    with Resolver.from_datapacks(
        datapack_paths=list(paths.values()), warm=False
    ) as resolver:
        yield resolver


def _verdict(result) -> tuple:
    return (
        result.status,
        result.entity_id,
        result.is_spelling_correction,
        [(c.entity_id, c.score) for c in result.candidates],
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("DENVER", "geo/denver"),
        ("NEW YORK", "geo/nyc"),
        ("SWIFT", "geo/swift"),
        ("KARACHI", "geo/karachi"),
        ("TAOS", None),
        ("CISCO", None),
    ],
)
def test_place_in_capitals_matches_as_in_title_case(places, text, expected):
    result = places.resolve(text)
    assert result.is_ambiguous == (expected is None)
    assert result.entity_id == expected
    assert _verdict(result) == _verdict(places.resolve(text.title()))

    [row] = places.bulk(values=[text], to=None).source
    assert _verdict(row) == _verdict(result)
    if expected is not None:
        ids = [f"geo/{i}" for i, _, _ in _PLACES]
        assert places.snap(query=text, candidates=ids) == expected


@pytest.mark.parametrize(
    ("text", "owner"),
    [("EMEA", "geo/emea"), ("NASA", "geo/nasa"), ("LODZ", "geo/lodz")],
)
def test_village_or_accented_name_in_capitals_is_found(places, text, owner):
    """The caller's data has no organization with these names."""
    ids = [f"geo/{i}" for i, _, _ in _PLACES]
    typed = {"entity_types": {"geo.city", "geo.admin2", "geo.admin4"}}
    for context in (None, typed):
        assert places.resolve_id(text, context=context) == owner
        [row] = places.bulk(values=[text], to=None, context=context).source
        assert row.entity_id == owner
        assert places.snap(query=text, candidates=ids, context=context) == owner
    assert places.resolve_id(text.title()) == owner


def test_text_that_is_not_a_place_name_stays_an_acronym(places):
    for text in ("DENVR", "SWIFTT"):
        assert places.resolve_id(text, on_ambiguous="null") is None
    assert places.resolve_id("Denvr") == "geo/denver"
    typed = {"entity_types": {"geo.city", "geo.admin2", "geo.admin4"}}
    assert places.resolve_id("DENVR", context=typed, on_ambiguous="null") is None
    # The name of the city is not read as a misspelt region.
    region = {"entity_types": {"geo.admin1"}}
    for text in ("Denver", "DENVER"):
        assert places.resolve_id(text, context=region) is None


@pytest.mark.parametrize(
    "context",
    [
        {"country": "US"},
        {"parent_ids": ["geo/usa"]},
        {"entity_types": {"geo.admin1", "org.company"}},
    ],
)
def test_only_owners_the_context_allows_decide_how_capitals_are_read(places, context):
    assert places.resolve_id("GEORGIA") == "geo/georgia"
    assert places.resolve_id("GEORGIA", context=context) == "geo/georgia-us"


def test_a_name_outside_the_country_does_not_admit_a_similar_one(places):
    for text in ("Cambray", "CAMBRAY"):
        assert places.resolve_id(text, context={"country": "FR"}) is None


def test_only_the_snap_candidates_decide_how_capitals_are_read(places):
    assert places.snap(query="GEORGIA", candidates=["geo/georgia-us"]) == (
        "geo/georgia-us"
    )


def test_a_country_out_of_scope_is_not_read_as_part_of_another_name(with_orgs):
    result = with_orgs.resolve("Republic of France", context={"country": "US"})
    assert result.entity_id is None


def test_region_with_the_name_wins_over_the_town(places):
    assert places.resolve_id("MENA") == "geo/mena"
    only_places = {"entity_types": {"geo.region", "geo.city"}}
    assert places.resolve_id("MENA", context=only_places) == "geo/mena"
    # The town is written so.
    assert places.resolve("Mena").is_ambiguous


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A village is stored without the accents, or with the state in its name.
        ("Sao Paulo", "geo/saopaulo"),
        ("São Paulo", "geo/saopaulo"),
        ("San Antonio, Texas", "geo/sanantonio"),
        # "Bâle" is only another name of Basel.
        ("Bale", "geo/bale"),
        # A statistical region inside a country is one of its places.
        ("Dubai", "geo/dubai"),
    ],
)
def test_a_well_known_city_wins_over_a_record_written_like_the_text(
    places, text, expected
):
    assert places.resolve_id(text) == expected


def test_organization_with_the_name_wins_over_the_town(with_orgs):
    assert with_orgs.resolve("Irena").is_ambiguous
    result = with_orgs.resolve("IRENA")
    assert result.entity_id == "org/irena"
    assert "geo/irena" in {c.entity_id for c in result.candidates}

    shared = with_orgs.resolve("DESA")
    assert shared.is_ambiguous
    assert [c.entity_id for c in shared.candidates[:2]] == ["org/desa1", "org/desa2"]

    for text, owner, town in (
        ("IRENA", "org/irena", "geo/irena"),
        ("OSTRA", "org/relief", "geo/ostra"),
    ):
        for candidates in ([owner, town], [town, owner]):
            assert with_orgs.snap(query=text, candidates=candidates) == owner
        assert with_orgs.snap(query=text, candidates=[town]) == town
    # A town ranks after the organization, and still before an inexact match.
    assert (
        with_orgs.snap(query="DENVER", candidates=["org/fund", "geo/denver"])
        == "geo/denver"
    )


@pytest.mark.parametrize(
    ("text", "rules", "expected"),
    [
        ("OSTRA", {}, "org/relief"),
        ("OSTRA", {"min_tier": "exact"}, "org/relief"),
        ("OSTRA", {"prefer_types": "geo.city"}, "geo/ostra"),
        ("IRENA", {"min_tier": "exact"}, "org/irena"),
        ("IRENA", {"prefer_types": "geo.city"}, "geo/irena"),
        ("IRENA", {"prefer_types": "org"}, "org/irena"),
        ("DESA", {"prefer_types": "geo.city"}, "geo/desa"),
        # Two towns have the name, so the preference leaves it ambiguous.
        ("ORSK", {"prefer_types": "geo.city"}, None),
        ("ORSK", {}, "org/orsk"),
    ],
)
def test_place_yields_only_to_a_match_the_rules_accept(
    with_orgs, text, rules, expected
):
    result = with_orgs.resolve(text, **rules)
    assert result.entity_id == expected
    assert result.query_text == text
    [row] = with_orgs.bulk(values=[text], to=None, **rules).source
    assert _verdict(row) == _verdict(result)

    default = with_orgs.resolve(text)
    applied = result.explain().applied_rules
    if (result.status, result.entity_id) == (default.status, default.entity_id):
        assert applied == []
        return
    [(rule, value)] = rules.items()
    [line] = applied
    assert f'{rule}="{value}"' in line
    losers = [default.entity_id] if default.is_resolved else ["org/desa1", "org/desa2"]
    for entity_id in (*losers, expected or "geo/orsk"):
        assert entity_id in line


@pytest.fixture(scope="module")
def warehouses() -> Iterator[str]:
    with Resolver.from_records(
        [
            {"id": "first", "name": "Harbour Depot", "code": "DENVER"},
            {"id": "second", "name": "Depot Two", "code": "NEW YORK"},
            {"id": "named", "name": "Taos"},
        ],
        domain="custom",
        id="id",
        name="name",
        codes=["code"],
        cache=False,
        warm=False,
    ) as custom:
        yield custom._selection.bases[0].load_path


@pytest.mark.parametrize("packs", [("geo",), ("geo", "org")], ids="+".join)
def test_custom_code_or_name_wins_over_the_town(paths, warehouses, packs):
    selected = [*(paths[pack] for pack in packs), warehouses]
    expected = {
        "DENVER": "custom/first",
        "NEW YORK": "custom/second",
        "TAOS": "custom/named",
        "SWIFT": "geo/swift",
        # The rules are the same in title case, and for a misspelt name.
        "Denver": "custom/first",
        "Harbour Depto": "custom/first",
    }
    ids = [*expected.values(), "geo/denver", "geo/nyc", "geo/taos1"]
    with Resolver.from_datapacks(datapack_paths=selected, warm=False) as mixed:
        for text, owner in expected.items():
            assert mixed.resolve_id(text) == owner
            [row] = mixed.bulk(values=[text], to=None).source
            assert row.entity_id == owner
            assert mixed.snap(query=text, candidates=ids) == owner
            assert mixed.diagnostics.search(text)[0].entity_id == owner
        # The caller can still ask for the city.
        city = {"entity_types": {"geo.city"}}
        assert mixed.resolve_id("DENVER", context=city) == "geo/denver"


@pytest.mark.parametrize("text", ["Norway State", "Norway (state)", "State of Norway"])
def test_a_town_with_the_name_of_a_country_is_no_state(places, text):
    assert places.resolve("Norway").entity_id == "geo/norway"
    assert places.resolve(text).entity_id != "geo/norwaytown"


def test_place_does_not_yield_when_the_caller_gave_it_the_name(paths):
    with (
        Resolver.from_datapacks(datapack_paths=[paths["geo"]], warm=False) as geo,
        geo.augment(
            [{"name": "Irena", "alias": "Halo"}],
            link_on=["name"],
            add_aliases=["alias"],
            cache=False,
            on_miss="error",
        ) as named,
        Resolver.from_datapacks(
            datapack_paths=[*paths.values(), named._loaded_overlays[-1].base_path],
            warm=False,
        ) as resolver,
    ):
        ids = ["org/halo", "geo/irena"]
        assert resolver.resolve_id("HALO") == "org/halo"
        assert resolver.resolve("Halo").is_ambiguous
        assert resolver.snap(query="HALO", candidates=ids) == "org/halo"
        assert resolver.snap(query="Halo", candidates=ids) is None


def test_parse_reads_capitals_as_an_acronym(places):
    assert places.parse("STAFF FROM SWIFT MET IN DENVER").entities == []
    assert [e.entity_id for e in places.parse("Staff met in Denver").entities] == [
        "geo/denver"
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A word or a number that is also the name of a small place.
        ("House No. 744", []),
        ("They met in the house.", []),
        ("An english teacher in Denver", ["geo/denver"]),
        ("Rua do Rosario, 1", []),
        # The text says where the place is.
        ("born in House, Texas", ["geo/house", "geo/texas"]),
        ("From House, Texas", ["geo/house", "geo/texas"]),
        ("12 Opera House, Texas", ["geo/texas"]),
        # A city with the name of a word.
        ("We flew to Nice.", ["geo/nice"]),
        ("a nice hotel", []),
        ("Fighting reached Goma.", ["geo/goma"]),
        # "QC" is not Quezon City here.
        ("12 Rue X, Montréal, QC", ["geo/montreal"]),
        ("12 Rue X, Vancouver, BC", ["geo/vancouver", "geo/bc"]),
    ],
)
def test_parse_reads_ordinary_words_and_short_codes_in_addresses(
    places, text, expected
):
    found = [e.entity_id for e in places.parse(text).entities if e.entity_id]
    assert found == expected
