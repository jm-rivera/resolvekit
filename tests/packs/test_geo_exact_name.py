"""Tests for the geo sources that look up a complete name."""

import threading
import time
from collections.abc import Iterator
from dataclasses import replace

import pytest

from resolvekit import Resolver
from resolvekit.capabilities import ExactMatching
from resolvekit.core.explain import NullTraceSink
from resolvekit.core.model import (
    EntityRecord,
    GenerationContext,
    MatchTier,
    NormalizedText,
    Query,
    ResolutionContext,
    ResolutionStatus,
)
from resolvekit.core.store import EntityStore
from resolvekit.packs.geo.sources.exact_name import GeoExactNameSource
from resolvekit.packs.geo.sources.folded_name import GeoFoldedNameSource
from resolvekit.packs.geo.sources.optional_phrase import GeoOptionalPhraseSource

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_entity(
    entity_id: str,
    entity_type: str,
    *,
    prominence: float | None = None,
) -> EntityRecord:
    attrs: dict[str, str | int | float | bool] = {}
    if prominence is not None:
        attrs["prominence"] = prominence
    return EntityRecord(
        entity_id=entity_id,
        entity_type=entity_type,
        canonical_name=entity_id,
        canonical_name_norm=entity_id.lower(),
        attributes=attrs,
    )


def _make_ctx(
    raw_text: str,
    normalized: str,
    store: EntityStore,
    *,
    budget: int = 10,
) -> GenerationContext:
    return GenerationContext(
        query=Query(
            raw_text=raw_text,
            normalized=NormalizedText(original=raw_text, normalized=normalized),
        ),
        context=ResolutionContext(),
        store=store,
        budget=budget,
        trace=NullTraceSink(),
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestGeoExactNameSource:
    def test_source_properties(self):
        source = GeoExactNameSource()
        assert source.name == "geo_exact_name"
        assert source.supports("geo") is True
        assert source.supports("org") is False

    def test_finds_by_canonical_name(self):
        usa = _make_entity("country/USA", "geo.country", prominence=0.99)

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return usa if entity_id == "country/USA" else None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                if value_norm == "united states of america" and (
                    name_kinds is None or "canonical" in name_kinds
                ):
                    return ["country/USA"]
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        source = GeoExactNameSource()
        ctx = _make_ctx(
            "United States of America",
            "united states of america",
            MockStore(),
        )
        evidence = source.generate(ctx)

        assert len(evidence) == 1
        assert evidence[0].source_name == "geo_exact_name"
        assert evidence[0].matched_field == "name.canonical"
        assert evidence[0].raw_score == 1.0

    def test_finds_by_alias_name(self):
        """An entity matched only via alias still surfaces in the merged result set."""
        usa = _make_entity("country/USA", "geo.country", prominence=0.99)

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return usa if entity_id == "country/USA" else None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                # "america" is not a canonical name, but is an alias
                if value_norm == "america" and name_kinds and "canonical" in name_kinds:
                    return []
                if value_norm == "america":
                    return ["country/USA"]
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        source = GeoExactNameSource()
        ctx = _make_ctx("America", "america", MockStore())
        evidence = source.generate(ctx)

        assert len(evidence) == 1
        assert evidence[0].matched_field == "name.alias"
        assert evidence[0].raw_score == 0.95

    def test_returns_empty_for_no_match(self):
        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        source = GeoExactNameSource()
        ctx = _make_ctx("Nonexistent Place", "nonexistent place", MockStore())
        evidence = source.generate(ctx)
        assert len(evidence) == 0

    def test_canonical_wins_on_collision(self):
        """Same entity_id returned by both lookups — one evidence, canonical wins."""
        usa = _make_entity("country/USA", "geo.country", prominence=0.99)

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return usa if entity_id == "country/USA" else None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                # Both canonical and alias lookups return the same id
                return ["country/USA"]

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        source = GeoExactNameSource()
        ctx = _make_ctx("USA", "usa", MockStore())
        evidence = source.generate(ctx)

        assert len(evidence) == 1
        assert evidence[0].entity_id == "country/USA"
        assert evidence[0].raw_score == 1.0
        assert evidence[0].matched_field == "name.canonical"

    def test_prominent_entity_survives_budget(self):
        """High-prominence country survives budget cap via type-specificity-first ordering.

        Even when placed last alphabetically by entity_id, type-specificity-first
        ordering ensures a high-prominence country ranks above filler cities.
        """
        budget = 5
        # N+1 ids where N == budget; country is the last one alphabetically
        country_id = "country/ZZZ"
        filler_ids = [f"geoId/{i:04d}" for i in range(budget)]  # 5 fillers

        country = _make_entity(country_id, "geo.country", prominence=0.9)
        fillers = {eid: _make_entity(eid, "geo.city") for eid in filler_ids}

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                if entity_id == country_id:
                    return country
                return fillers.get(entity_id)

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                # All returned via canonical; country sorts last by entity_id
                if name_kinds and "canonical" in name_kinds:
                    return [*filler_ids, country_id]
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        source = GeoExactNameSource()
        ctx = _make_ctx("Springfield", "springfield", MockStore(), budget=budget)
        evidence = source.generate(ctx)

        assert len(evidence) == budget
        entity_ids_out = {e.entity_id for e in evidence}
        assert country_id in entity_ids_out, "country must survive the budget cap"
        # At least one filler is dropped (N+1 candidates → N kept)
        dropped = set(filler_ids) - entity_ids_out
        assert len(dropped) >= 1, "a low-prominence filler must be dropped"

    def test_country_survives_many_junk_canonical_collisions(self):
        """geo.country alias survives when N==budget canonical junk admin2 owners collide.

        Type-specificity-first ordering (country=0 < admin=99) ensures the country
        alias sorts ahead of budget canonical admins with the same name.
        """
        budget = 10
        country_id = "country/CPV"
        # N==budget junk canonical admin2 owners
        junk_ids = [f"wikidataId/Q{i:05d}" for i in range(budget)]

        country = _make_entity(country_id, "geo.country", prominence=0.85)
        junks = {eid: _make_entity(eid, "geo.admin2") for eid in junk_ids}

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                if entity_id == country_id:
                    return country
                return junks.get(entity_id)

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                if name_kinds and "canonical" in name_kinds:
                    return list(junk_ids)  # N==budget junk canonical owners
                # alias path returns the country
                return [country_id]

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        source = GeoExactNameSource()
        ctx = _make_ctx("Cabo Verde", "cabo verde", MockStore(), budget=budget)
        evidence = source.generate(ctx)

        assert len(evidence) == budget
        entity_ids_out = {e.entity_id for e in evidence}
        assert country_id in entity_ids_out, (
            "geo.country must survive the cap ahead of rank-99 junk canonical owners"
        )
        # Country is first (type_rank=0 beats all rank-99 junks)
        assert evidence[0].entity_id == country_id

    def test_alias_country_does_not_displace_canonical_owner(self):
        """Both canonical admin2 and alias country surface; country sorts AHEAD.

        Type-specificity-first ordering: country (rank 0) sorts before admin2
        (rank 99) regardless of name_kind. Both reach the scorer. The country
        carries alias scores (0.95/name.alias), admin carries canonical scores
        (1.0/name.canonical).
        """
        admin_id = "wikidataId/Q22062741"  # junk admin2
        country_id = "country/ISL"

        admin = _make_entity(admin_id, "geo.admin2", prominence=0.3)
        country = _make_entity(country_id, "geo.country", prominence=0.8)

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                if entity_id == admin_id:
                    return admin
                if entity_id == country_id:
                    return country
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                if name_kinds and "canonical" in name_kinds:
                    return [admin_id]
                # alias path
                return [country_id]

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        source = GeoExactNameSource()
        ctx = _make_ctx("Islandia", "islandia", MockStore())
        evidence = source.generate(ctx)

        assert len(evidence) == 2, (
            "both admin2 and country must surface (guard removed)"
        )

        ids_out = [e.entity_id for e in evidence]
        assert country_id in ids_out
        assert admin_id in ids_out

        country_ev = next(e for e in evidence if e.entity_id == country_id)
        admin_ev = next(e for e in evidence if e.entity_id == admin_id)

        # Scores preserved through merge
        assert admin_ev.raw_score == 1.0
        assert admin_ev.matched_field == "name.canonical"
        assert country_ev.raw_score == 0.95
        assert country_ev.matched_field == "name.alias"

        # type-specificity-first: country (rank 0) sorts AHEAD of admin (rank 99)
        assert evidence[0].entity_id == country_id, (
            "country must sort ahead of junk canonical admin2 (type-specificity-first)"
        )


# ---------------------------------------------------------------------------
# Names typed without their accents
# ---------------------------------------------------------------------------

_PLACES = [
    ("lodz", "Łódź", "geo.city"),
    ("dakdoa", "Đắk Đoa", "geo.admin2"),
    ("kirkagac", "K\N{LATIN SMALL LETTER DOTLESS I}rkağaç", "geo.admin2"),
    ("tromso", "Tromsø", "geo.city"),
    ("kucove", "Kuçovë", "geo.admin1"),
    # The accent is all that separates these two.
    ("accented", "Källby", "geo.city"),
    ("plain", "Kallby", "geo.city"),
    ("sable", "Sable", "geo.city"),
    ("sablé", "Sablé", "geo.admin2"),
    ("pena1", "Peña", "geo.city"),
    ("pena2", "Peña", "geo.city"),
    ("pena3", "Peña Nueva", "geo.city"),
    ("hue", "Huế", "geo.city"),
    ("cad", "Çad", "geo.country"),
    ("marken", "Marken", "geo.city"),
]


def _open_places() -> Resolver:
    return Resolver.from_records(
        [{"id": id_, "name": name, "type": kind} for id_, name, kind in _PLACES],
        domain="geo",
        id="id",
        name="name",
        entity_type="type",
        cache=False,
        warm=False,
    )


@pytest.fixture(scope="module")
def places() -> Iterator[Resolver]:
    with _open_places() as resolver:
        yield resolver


@pytest.fixture
def listings(places: Resolver, monkeypatch) -> list[frozenset[str] | None]:
    """The type filter of each name listing, for a source with nothing cached."""
    store = places.store_for("geo")
    read = store.iter_names
    calls = []

    def iter_names(*, entity_type_prefixes=None, with_name_meta=False):
        calls.append(entity_type_prefixes)
        return read(
            entity_type_prefixes=entity_type_prefixes, with_name_meta=with_name_meta
        )

    monkeypatch.setattr(store, "iter_names", iter_names)
    return calls


def _fold(store: EntityStore, text: str, **fields) -> GenerationContext:
    return replace(_make_ctx(text, text.casefold(), store), **fields)


@pytest.mark.parametrize(
    ("typed", "stored", "expected"),
    [
        ("Lodz", "Łódź", "geo/lodz"),
        ("Dak Doa", "Đắk Đoa", "geo/dakdoa"),
        ("Kirkagac", "K\N{LATIN SMALL LETTER DOTLESS I}rkağaç", "geo/kirkagac"),
        ("Tromso", "Tromsø", "geo/tromso"),
        ("Tromsö", "Tromsø", "geo/tromso"),
        ("kucove", "Kuçovë", "geo/kucove"),
    ],
)
def test_unaccented_name_is_a_correction(places, typed, stored, expected):
    literal = places.resolve(stored, as_result=True)
    assert (literal.entity_id, literal.is_spelling_correction) == (expected, False)

    result = places.resolve(typed, as_result=True)
    assert (result.entity_id, result.is_spelling_correction) == (expected, True)
    assert result.match_tier is MatchTier.EXACT_NAME
    assert places.resolve_id(typed, min_tier="exact") is None
    assert places.resolve_id(typed, min_tier="fts") is None
    bulk = places.bulk(values=[typed, stored], to=None, output="record")
    assert [(r.entity_id, r.is_spelling_correction) for r in bulk.source] == [
        (expected, True),
        (expected, False),
    ]
    ids = [f"geo/{id_}" for id_, _, _ in _PLACES]
    assert places.snap(query=typed, candidates=ids) == expected


def test_names_that_differ_only_in_accents_keep_their_owners(places):
    for typed, expected in (("Källby", "geo/accented"), ("Kallby", "geo/plain")):
        result = places.resolve(typed, as_result=True)
        assert (result.entity_id, result.is_spelling_correction) == (expected, False)


def test_literal_name_out_of_scope_does_not_hide_the_accented_one(places):
    result = places.resolve(
        "Sable", context={"entity_types": {"geo.admin2"}}, as_result=True
    )
    assert (result.entity_id, result.is_spelling_correction) == ("geo/sablé", True)


def test_shared_accented_name_stays_ambiguous(places):
    result = places.resolve("Pena", as_result=True)
    assert result.is_ambiguous
    assert {c.entity_id for c in result.candidates} == {"geo/pena1", "geo/pena2"}


@pytest.mark.parametrize("typed", ["Loda Wielka", "Zzyzx", "CAD", "cad", "Hue"])
def test_absent_and_short_names_do_not_match(places, typed):
    assert places.resolve_id(typed, on_ambiguous="null") is None


def test_exact_matching_alone_accepts_only_stored_names():
    with Resolver.from_records(
        [
            {"id": "lodz", "name": "Łódź", "type": "geo.city"},
            {"id": "togo", "name": "Togo", "type": "geo.country"},
        ],
        domain="geo",
        id="id",
        name="name",
        entity_type="type",
        cache=False,
        capabilities=[ExactMatching()],
    ) as strict:
        assert strict.resolve_id("Łódź") == "geo/lodz"
        assert strict.resolve_id("Lodz") is None
        assert strict.resolve_id("Togo") == "geo/togo"
        assert strict.resolve_id("Republic of Togo") is None


def test_alias_added_by_augment_is_found_without_accents(places):
    with places.augment(
        [{"name": "Tromsø", "alias": "Paříž severu"}],
        link_on=["name"],
        columns={"name": "name"},
        add_aliases="alias",
        cache=False,
    ) as augmented:
        result = augmented.resolve("Pariz severu", as_result=True)
        assert (result.entity_id, result.is_spelling_correction) == ("geo/tromso", True)
        assert augmented.resolve_id("Lodz") == "geo/lodz"


def test_accents_missing_from_the_stored_name_are_not_ignored(places):
    ctx = _fold(places.store_for("geo"), "Märken")
    assert GeoFoldedNameSource().generate(ctx) == []


def test_names_are_listed_once_and_only_when_needed(places, listings):
    store = places.store_for("geo")
    source = GeoFoldedNameSource()
    expired = _fold(store, "Lodz", deadline=0.0)
    for unneeded in (_fold(store, "Łódź"), _fold(store, "Kallby"), expired):
        assert source.generate(unneeded) == []
    assert listings == []

    for _ in range(2):
        assert [e.entity_id for e in source.generate(_fold(store, "Lodz"))] == [
            "geo/lodz"
        ]
    assert listings == [None]


def test_warm_reads_the_names_before_the_first_query(monkeypatch):
    with _open_places() as resolver:
        resolver.warm()

        def iter_names(**_):
            raise AssertionError("the names were read again")

        monkeypatch.setattr(resolver.store_for("geo"), "iter_names", iter_names)
        assert resolver.resolve_id("Lodz") == "geo/lodz"
        scope = {"entity_types": {"geo.admin1"}}
        assert resolver.resolve_id("Kucove", context=scope) == "geo/kucove"


def test_caller_with_a_deadline_does_not_wait_for_another_read(places, monkeypatch):
    store = places.store_for("geo")
    read = store.iter_names
    source = GeoFoldedNameSource()
    reading, resume = threading.Event(), threading.Event()

    def iter_names(**options):
        reading.set()
        assert resume.wait(timeout=30)
        return read(**options)

    monkeypatch.setattr(store, "iter_names", iter_names)
    reader = threading.Thread(target=source._warm_from, args=(store,))
    reader.start()
    try:
        assert reading.wait(timeout=30)
        soon = _fold(store, "Lodz", deadline=time.monotonic() + 0.05)
        assert source.generate(soon) == []
    finally:
        resume.set()
        reader.join()
    assert [e.entity_id for e in source.generate(_fold(store, "Lodz"))] == ["geo/lodz"]


def test_country_scope_does_not_list_cities(places, listings):
    store = places.store_for("geo")
    scope = ResolutionContext(entity_types=frozenset({"geo.admin1"}))
    [hit] = GeoFoldedNameSource().generate(_fold(store, "Kucove", context=scope))
    assert hit.entity_id == "geo/kucove"
    [prefixes] = listings
    assert prefixes is not None
    assert "geo.city" not in prefixes


def test_store_that_cannot_list_names_finds_nothing(places, monkeypatch):
    store = places.store_for("geo")

    def iter_names(**_):
        raise NotImplementedError

    monkeypatch.setattr(store, "iter_names", iter_names)
    assert GeoFoldedNameSource().generate(_fold(store, "Lodz")) == []


@pytest.fixture(scope="module")
def near_countries() -> Iterator[Resolver]:
    """The bundled countries beside places one letter away from them."""
    rows = [
        {"id": "cermany", "name": "Čermany"},
        {"id": "lodz", "name": "Łódź"},
    ]
    with (
        Resolver.from_records(
            [row | {"type": "geo.admin3"} for row in rows],
            domain="geo",
            id="id",
            name="name",
            entity_type="type",
            cache=False,
            warm=False,
        ) as local,
        Resolver.from_modules(module_ids=["geo.countries"], warm=False) as countries,
        Resolver.from_datapacks(
            datapack_paths=[
                r._selection.bases[0].load_path for r in (countries, local)
            ],
            warm=False,
        ) as opened,
    ):
        yield opened


def test_country_one_typo_away_competes_with_an_unaccented_place(near_countries):
    result = near_countries.resolve("Cermany", as_result=True)
    assert result.is_ambiguous
    assert [c.entity_id for c in result.candidates] == ["country/DEU", "geo/cermany"]
    assert all(c.is_spelling_correction for c in result.candidates)
    [row] = near_countries.bulk(values=["Cermany"], to=None, output="record").source
    assert row.is_ambiguous

    # Capitals refuse the village as an acronym, which does not favour the country.
    capitals = near_countries.resolve("CERMANY", as_result=True)
    assert capitals.status is ResolutionStatus.NO_MATCH
    assert [c.entity_id for c in capitals.candidates] == ["geo/cermany", "country/DEU"]
    assert near_countries.resolve_id("TURKIYE") == "country/TUR"
    assert near_countries.resolve_id("GERMANI") == "country/DEU"

    scope = {"entity_types": {"geo.admin3"}}
    assert near_countries.resolve_id("Cermany", context=scope) == "geo/cermany"
    assert near_countries.resolve_id("Čermany") == "geo/cermany"
    assert near_countries.resolve_id("Lodz") == "geo/lodz"


# ---------------------------------------------------------------------------
# Countries behind a phrase such as "republic of"
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def republics() -> Iterator[Resolver]:
    rows = [
        ("slovakia", "Slovakia", "geo.country"),
        ("panama", "Panamá", "geo.country"),
        ("panama-city", "Panama", "geo.city"),
        ("mexico", "Mexico", "geo.country"),
        ("mexico-town", "Mexico", "geo.city"),
        ("cog", "Congo", "geo.country"),
        ("cod", "Congo", "geo.country"),
        ("georgia", "Georgia", "geo.country"),
        ("us-georgia", "Georgia", "geo.admin1"),
        ("texas", "Texas", "geo.admin1"),
        ("cuba", "Cuba", "geo.country"),
        ("town", "Republic of Cuba", "geo.city"),
        ("peru", "Peru", "geo.country"),
        ("quarter", "República de Peru", "geo.city"),
        ("chad", "Çad", "geo.country"),
    ]
    with Resolver.from_records(
        [{"id": id_, "name": name, "type": kind} for id_, name, kind in rows],
        domain="geo",
        id="id",
        name="name",
        entity_type="type",
        cache=False,
        warm=False,
    ) as resolver:
        yield resolver


@pytest.mark.parametrize(
    ("text", "types", "expected"),
    [
        ("Republic of Slovakia", (), ["geo/slovakia"]),
        ("Republica de Panama", (), ["geo/panama"]),
        # A state or city of the same name does not compete, and is never returned.
        ("Republic of Georgia", (), ["geo/georgia"]),
        ("Republic of Georgia", ("geo.country",), ["geo/georgia"]),
        ("Republic of Georgia", ("geo.admin1",), []),
        ("Republic of Mexico", (), ["geo/mexico"]),
        ("Republic of Mexico", ("geo.city",), []),
        ("Republic of Texas", (), []),
        # Two countries have the name.
        ("Republic of Congo", (), []),
        # The whole text is a stored name, even out of scope or without accents.
        ("Republic of Cuba", ("geo.country",), []),
        ("Republica de Peru", (), []),
        ("Republic of Peru", (), ["geo/peru"]),
        # Three letters read as a code.
        ("Republic of Cad", (), []),
    ],
)
def test_phrase_leads_only_to_the_sole_country(republics, text, types, expected):
    context = ResolutionContext(entity_types=frozenset(types) or None)
    result = republics.resolve(text, context=context, as_result=True)
    by_phrase = [
        candidate.entity_id
        for candidate in result.candidates
        for evidence in candidate.top_evidence
        if evidence.source_name == "geo_optional_phrase"
    ]
    assert by_phrase == expected


@pytest.mark.parametrize("warm", [False, True])
def test_unaccented_stored_name_wins_whether_warm_or_not(warm):
    with Resolver.from_records(
        [
            {"id": "country", "name": "Peru", "type": "geo.country"},
            {"id": "city", "name": "República de Peru", "type": "geo.city"},
        ],
        domain="geo",
        id="id",
        name="name",
        entity_type="type",
        cache=False,
        warm=False,
    ) as resolver:
        if warm:
            resolver.warm()
        countries = {"entity_types": {"geo.country"}}
        text = "Republica de Peru"
        assert resolver.resolve_id(text, context=countries) is None
        assert resolver.resolve_id(text) == "geo/city"


@pytest.mark.parametrize("in_capitals", [False, True])
@pytest.mark.parametrize(
    ("country", "city"),
    [("Irak", "République d'Irak"), ("Guinée-Bissau", "République de Guinée-Bissau")],
)
def test_every_spelling_of_a_stored_full_name_stops_the_phrase(
    country, city, in_capitals
):
    def spellings(name: str) -> set[str]:
        plain = name.replace("é", "e")
        return {
            form.replace("'", apostrophe).replace("-", dash)
            for form in (name, plain)
            for apostrophe in "'\u2018\u2019\u02bc\u00b4`"
            for dash in "-\u2010\u2011\u2013\u2014"
        }

    typed = {text.upper() if in_capitals else text for text in spellings(city)}
    curly = city.replace("'", "\u2019").replace("-", "\u2013")
    for stored in (city, curly, city.replace("é", "e"), curly.replace("é", "e")):
        with Resolver.from_records(
            [
                {"id": "country", "name": country, "type": "geo.country"},
                {"id": "city", "name": stored, "type": "geo.city"},
            ],
            domain="geo",
            id="id",
            name="name",
            entity_type="type",
            cache=False,
            warm=False,
        ) as resolver:
            for text in typed:
                # Accents that the stored name lacks are not ignored.
                accent_missing = "É" in text.upper() and "é" not in stored
                expected = None if accent_missing else "geo/city"
                assert (stored, text, resolver.resolve_id(text)) == (
                    stored,
                    text,
                    expected,
                )
                assert resolver.snap(query=text, candidates=["geo/country"]) is None
            rows = resolver.bulk(values=sorted(typed), to=None).source
            assert "geo/country" not in {row.entity_id for row in rows}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Republic of China", None),
        ("República de China", None),
        ("République de Chine", None),
        ("Republic of Viet Nam", None),
        ("Republic of Slovakia", "geo/sk"),
    ],
)
def test_exceptions_apply_to_a_list_with_its_own_ids(text, expected):
    names = {
        "cn": "China",
        "zh": "Chine",
        "tw": "Taiwan",
        "vn": "Việt Nam",
        "sk": "Slovakia",
    }
    with Resolver.from_records(
        [{"id": id_, "name": n, "type": "geo.country"} for id_, n in names.items()],
        domain="geo",
        id="id",
        name="name",
        entity_type="type",
        cache=False,
        warm=False,
    ) as resolver:
        assert resolver.resolve_id(text) == expected


def test_country_wins_over_a_city_of_the_same_name():
    with Resolver.from_records(
        [
            {"id": "country", "name": "Mexico", "type": "geo.country"},
            {"id": "city", "name": "Mexico", "type": "geo.city"},
        ],
        domain="geo",
        id="id",
        name="name",
        entity_type="type",
        cache=False,
        warm=False,
    ) as resolver:
        text = "Republic of Mexico"
        assert resolver.resolve_id(text) == "geo/country"
        [row] = resolver.bulk(values=[text], to=None).source
        assert row.entity_id == "geo/country"
        assert resolver.snap(query=text, candidates=["geo/country"]) == "geo/country"
        in_cities = {"entity_types": {"geo.city"}}
        assert resolver.resolve_id(text, context=in_cities) is None


@pytest.mark.parametrize(
    ("text", "allowed", "expected"),
    [
        ("Republic of Mexico", "geo/mexico", ["geo/mexico"]),
        ("Republic of Mexico", "geo/mexico-town", []),
        # A scope that holds one of two countries does not decide between them.
        ("Republic of Congo", "geo/cog", []),
    ],
)
def test_scope_can_only_refuse_the_country(republics, text, allowed, expected):
    source = GeoOptionalPhraseSource(GeoFoldedNameSource())
    ctx = _fold(
        republics.store_for("geo"), text, allowed_entity_ids=frozenset({allowed})
    )
    assert [e.entity_id for e in source.generate(ctx)] == expected
