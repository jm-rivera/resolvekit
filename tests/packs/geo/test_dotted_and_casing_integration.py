"""Integration regression tests for dotted-abbreviation and mixed-case resolution.

'U.S.A.' resolved to politicalParty/SocialistPartyUSA (geo
suppressed by the punctuation-noise gate); 'U.K.' returned None.

'fRaNcE' / 'CHIna' went ambiguous and 'SUDan' returned None
because the AutoRouter dropped the geo pack for 50-74%-uppercase names.

These exercise the full Resolver so the gate, routing, and scoring fixes are
validated together. Acronym-admin suppression (NASA -> "Nasa") must still hold.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from resolvekit import AmbiguousResolutionError, Resolver


@pytest.fixture(scope="module")
def resolver() -> Resolver:
    return Resolver.auto()


# Dotted abbreviations resolve to the correct geo entity.
@pytest.mark.parametrize(
    "query,expected",
    [
        ("U.S.A.", "country/USA"),
        ("U.S.A", "country/USA"),
        ("U.K.", "country/GBR"),
    ],
)
def test_dotted_abbreviation_resolves_to_country(resolver, query, expected):
    result = resolver.resolve(query)
    assert result.status.value == "resolved", f"{query!r} -> {result.status.value}"
    assert result.candidates[0].entity_id == expected


def test_dotted_dc_never_surfaces_an_org_entity(resolver):
    """'D.C.' must never rank an org pack entity first."""
    result = resolver.resolve("D.C.")
    assert result.candidates, "D.C. produced no candidates"
    top = result.candidates[0].entity_id
    assert not top.startswith(("org/", "politicalParty/")), top


@pytest.mark.requires_remote_data
def test_dotted_dc_resolves_to_washington_dc():
    """With the first admin tier loaded, 'D.C.' resolves to Washington, D.C."""
    with Resolver.from_modules(module_ids=["geo.countries", "geo.admin1"]) as resolver:
        result = resolver.resolve("D.C.")
    assert result.candidates
    assert result.candidates[0].entity_id == "geoId/11001"


# The null-marker gate must remain intact.
@pytest.mark.parametrize("query", ["#N/A", "N/A", "--", "?", "N.A.", "NA", "NULL"])
def test_null_markers_still_blocked(resolver, query):
    result = resolver.resolve(query)
    assert result.status.value != "resolved", (
        f"{query!r} resolved to "
        f"{result.candidates[0].entity_id if result.candidates else None}"
    )


# mixed-case country names resolve like their standard casings.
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


# Acronym-admin suppression must survive the dotted-form carve-out: a bare
# uppercase acronym must not leak a geo entity when only the bundled packs are
# loaded. With city data, SWIFT is the town of that name.
@pytest.mark.parametrize("query", ["NASA", "SWIFT", "EMEA"])
def test_bare_acronym_does_not_leak_geo_admin(resolver, query):
    result = resolver.resolve(query)
    top = result.candidates[0].entity_id if result.candidates else None
    if top is not None and top.startswith(("geoId/", "nuts/", "wikidataId/")):
        # geo candidate must not be an accepted resolution at admin/city tier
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
]
_ISO2 = {"usa": "US", "fra": "FR", "georgia": "GE"}
# An alias in a pack that is not one of the bundled modules is the caller's own.
_ALIASES = {"menatown": "Halo"}
_WITHIN = {"georgia-us": "usa", "cambray": "usa", "cambrai": "fra"}
# Strong enough to beat a region or tie with an organization of the same name.
_LARGE_TOWNS = {"menatown", "irena", "desa", "orsk1", "orsk2"}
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
                    "prominence": 1.0 if i in _LARGE_TOWNS else 0.0,
                    "iso2": _ISO2.get(i),
                    "alias": _ALIASES.get(i),
                }
                for i, name, kind in _PLACES
            ],
            domain="geo",
            attrs=["prominence"],
            codes=["iso2"],
            aliases="alias",
            id="id",
            name="name",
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
                [(f"geo/{i}", f"geo/{parent}") for i, parent in _WITHIN.items()],
            )
        with (
            closing(sqlite3.connect(Path(paths["org"]) / "entities.sqlite")) as store,
            store,
        ):
            store.execute(
                "UPDATE names SET name_kind = 'acronym' WHERE name_kind = 'alias'"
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
        datapack_paths=list(paths.values()), routing_mode="explicit", warm=False
    ) as resolver:
        yield resolver


def _verdict(result) -> tuple:
    return (
        result.status,
        result.entity_id,
        result.is_spelling_correction,
        [(c.entity_id, c.confidence) for c in result.candidates],
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("DENVER", "geo/denver"),
        ("NEW YORK", "geo/nyc"),
        ("SWIFT", "geo/swift"),
        ("TAOS", None),
        ("CISCO", None),
    ],
)
def test_place_in_capitals_matches_as_in_title_case(places, text, expected):
    result = places.resolve(text, as_result=True)
    assert result.is_ambiguous == (expected is None)
    assert result.entity_id == expected
    assert _verdict(result) == _verdict(places.resolve(text.title(), as_result=True))

    [row] = places.bulk(values=[text], to=None, output="record").source
    assert _verdict(row) == _verdict(result)
    if expected is not None:
        ids = [f"geo/{i}" for i, _, _ in _PLACES]
        assert places.snap(query=text, candidates=ids) == expected


@pytest.mark.parametrize(
    ("text", "owner"),
    [("EMEA", "geo/emea"), ("NASA", "geo/nasa"), ("LODZ", "geo/lodz")],
)
def test_village_or_accented_name_needs_a_place_type(places, text, owner):
    ids = [f"geo/{i}" for i, _, _ in _PLACES]
    typed = {"entity_types": {"geo.city", "geo.admin2", "geo.admin4"}}
    for context, expected in ((None, None), (typed, owner)):
        assert places.resolve_id(text, context=context) == expected
        [row] = places.bulk(
            values=[text], to=None, output="record", context=context
        ).source
        assert row.entity_id == expected
        assert places.snap(query=text, candidates=ids, context=context) == expected
    assert places.resolve_id(text.title()) == owner


def test_text_that_is_not_a_place_name_stays_an_acronym(places):
    for text in ("DENVR", "SWIFTT"):
        assert places.resolve_id(text, on_ambiguous="null") is None
    assert places.resolve_id("Denvr") == "geo/denver"
    typed = {"entity_types": {"geo.city", "geo.admin2", "geo.admin4"}}
    assert places.resolve_id("DENVR", context=typed, on_ambiguous="null") is None
    # The caller did not ask for the city, so its name does not count either.
    region = {"entity_types": {"geo.admin1"}}
    assert places.resolve_id("Denver", context=region) == "geo/denvera"
    assert places.resolve_id("DENVER", context=region) is None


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
    france = {"country": "FR"}
    assert places.resolve_id("Cambray", context=france) == "geo/cambrai"
    assert places.resolve_id("CAMBRAY", context=france) is None


def test_only_the_snap_candidates_decide_how_capitals_are_read(places):
    assert places.snap(query="GEORGIA", candidates=["geo/georgia-us"]) == (
        "geo/georgia-us"
    )


def test_a_country_out_of_scope_does_not_hide_an_organization(with_orgs):
    context = {"country": "US"}
    assert with_orgs.resolve_id("Republic of France", context=context) == "org/friends"


def test_domain_geo_reads_capitals_as_a_place(with_orgs):
    for text, owner in (("EMEA", "geo/emea"), ("NASA", "geo/nasa")):
        assert with_orgs.resolve_id(text) is None
        assert with_orgs.resolve_id(text, domain="geo") == owner
    assert with_orgs.resolve_id("IRENA", domain="geo") == "geo/irena"
    assert with_orgs.resolve_id("SWIFT", domain="org") is None


def test_region_with_the_name_wins_over_the_town(places):
    assert places.resolve_id("MENA") == "geo/mena"
    only_places = {"entity_types": {"geo.region", "geo.city"}}
    assert places.resolve_id("MENA", context=only_places) == "geo/mena"
    assert places.resolve_id("Mena") == "geo/menatown"


def test_organization_with_the_name_wins_over_the_town(with_orgs):
    assert with_orgs.resolve("Irena", as_result=True).is_ambiguous
    result = with_orgs.resolve("IRENA", as_result=True)
    assert result.entity_id == "org/irena"
    assert "geo/irena" in {c.entity_id for c in result.candidates}

    shared = with_orgs.resolve("DESA", as_result=True)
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
        ("OSTRA", {"min_tier": "acronym"}, "org/relief"),
        ("OSTRA", {"min_tier": "exact"}, "geo/ostra"),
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
    result = with_orgs.resolve(text, as_result=True, **rules)
    assert result.entity_id == expected
    assert result.query_text == text
    [row] = with_orgs.bulk(values=[text], to=None, output="record", **rules).source
    assert _verdict(row) == _verdict(result)

    # A caller's changes to either answer stay out of the cache.
    found = [c.model_copy(deep=True) for c in result.candidates]
    for candidate in (*result.candidates, *row.candidates):
        candidate.key_features.clear()
    again = with_orgs.resolve(text, as_result=True, **rules)
    [row] = with_orgs.bulk(values=[text], to=None, output="record", **rules).source
    assert list(again.candidates) == list(row.candidates) == found

    default = with_orgs.resolve(text, as_result=True)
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


def test_error_candidates_stay_out_of_the_cache(with_orgs):
    found = []
    for _ in range(2):
        with pytest.raises(AmbiguousResolutionError) as raised:
            # The organization has the acronym, and two towns have the name.
            with_orgs.resolve_id("PINE", min_tier="exact", on_ambiguous="raise")
        candidates = raised.value.candidates
        found.append([dict(c.key_features) for c in candidates])
        for candidate in candidates:
            candidate.key_features.clear()
    assert found[0] == found[1] != [{}, {}]


@pytest.fixture(scope="module")
def warehouses() -> Iterator[str]:
    with Resolver.from_records(
        [
            {"id": "first", "name": "Depot One", "code": "DENVER"},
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
    }
    ids = [*expected.values(), "geo/denver", "geo/nyc", "geo/taos1"]
    for mode in ("auto", "explicit"):
        with Resolver.from_datapacks(
            datapack_paths=selected, routing_mode=mode, warm=False
        ) as mixed:
            for text, owner in expected.items():
                assert mixed.resolve_id(text) == owner
                [row] = mixed.bulk(values=[text], to=None, output="record").source
                assert row.entity_id == owner
                assert mixed.snap(query=text, candidates=ids) == owner
                assert mixed.diagnostics.search(text)[0].entity_id == owner
            # The caller can still ask for the city.
            city = {"entity_types": {"geo.city"}}
            assert mixed.resolve_id("DENVER", context=city) == "geo/denver"


def test_place_does_not_yield_when_the_caller_gave_it_the_name(with_orgs):
    result = with_orgs.resolve("HALO", as_result=True)
    assert result.is_ambiguous
    assert {c.entity_id for c in result.candidates} == {"org/halo", "geo/menatown"}
    assert _verdict(result) == _verdict(with_orgs.resolve("Halo", as_result=True))
    ids = ["org/halo", "geo/menatown"]
    snapped = [with_orgs.snap(query=q, candidates=ids) for q in ("HALO", "Halo")]
    assert snapped == ["geo/menatown"] * 2


def test_parse_reads_capitals_as_an_acronym(places):
    assert places.parse("STAFF FROM SWIFT MET IN DENVER").entities == []
    assert [e.entity_id for e in places.parse("Staff met in Denver").entities] == [
        "geo/denver"
    ]
