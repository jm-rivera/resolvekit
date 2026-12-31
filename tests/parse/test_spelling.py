"""Names in free text that are misspelt or typed without their accents."""

from __future__ import annotations

import gc
import json
import shutil
import sqlite3
import time
import weakref
from collections.abc import Iterator
from contextlib import closing
from importlib import resources
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import resolvekit as rk
from resolvekit._core.model.query import ResolutionContext
from resolvekit._core.parse import engine, spelling
from resolvekit._core.parse.automaton import PackAutomaton
from resolvekit._core.parse.result import ParseResult
from resolvekit.capabilities import ExactMatching

NEAR_MISS_WORDS = ("chifre", "australe", "malaria", "standards", "vienna")


@pytest.fixture(scope="module")
def resolver() -> Iterator[rk.Resolver]:
    with rk.Resolver.from_modules(module_ids=["geo.countries"]) as opened:
        yield opened


def links(result: ParseResult) -> list[tuple[str, str | None, bool]]:
    return [(e.surface, e.entity_id, e.is_spelling_correction) for e in result]


def test_finds_a_lowercase_misspelt_name(resolver: rk.Resolver) -> None:
    text = "gross income in bangladseh 2020"
    [entity] = resolver.parse(text, correct_spelling=True)
    assert entity.entity_id == "country/BGD"
    assert entity.entity_type == "geo.country"
    assert (entity.start, entity.end) == (16, 26)
    assert entity.is_spelling_correction
    assert entity.score is not None


def test_default_does_not_correct(resolver: rk.Resolver) -> None:
    text = "gross income in bangladseh 2020"
    assert links(resolver.parse(text)) == []
    assert links(resolver.parse_bulk(values=[text])) == []


def test_default_never_builds_the_index(
    resolver: rk.Resolver, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(**_: object) -> None:
        raise AssertionError("spelling index built without correct_spelling=True")

    monkeypatch.setattr(spelling, "build_or_get_index", fail)
    resolver.parse("Kenya and bangladseh")
    resolver.parse_bulk(values=["Kenya and bangladseh"])


def test_exact_mentions_are_not_marked(resolver: rk.Resolver) -> None:
    result = resolver.parse("Germny and Kenya", correct_spelling=True)
    assert links(result) == [
        ("Germny", "country/DEU", True),
        ("Kenya", "country/KEN", False),
    ]


@pytest.mark.parametrize(
    ("text", "surface", "entity_id"),
    [
        ("Untied States of Amercia, 2019", "Untied States of Amercia", "country/USA"),
        ("aid to Cote d'Ivore.", "Cote d'Ivore", "country/CIV"),
        ("Café in Österreeich!", "Österreeich", "country/AUT"),
        # A decomposed accent takes two code points in the original.
        ("Se\u0301ne\u0301gla et mer", "Se\u0301ne\u0301gla", "country/SEN"),
        ("a  **Tanznia** &amp; b", "Tanznia", "country/TZA"),
        ("Weiß & Söhne: Mozambqiue", "Mozambqiue", "country/MOZ"),
        ("Lesotho/Kyrgystan", "Kyrgystan", "country/KGZ"),
        ("population \t burkna\n faso", "burkna\n faso", "country/BFA"),
    ],
)
def test_offsets_and_surface_come_from_the_original_text(
    resolver: rk.Resolver, text: str, surface: str, entity_id: str
) -> None:
    result = resolver.parse(text, correct_spelling=True)
    [entity] = [e for e in result if e.is_spelling_correction]
    assert (entity.surface, entity.entity_id) == (surface, entity_id)
    assert text[entity.start : entity.end] == surface


@pytest.mark.parametrize("word", NEAR_MISS_WORDS)
@pytest.mark.parametrize("case", [str.lower, str.title, str.upper])
def test_near_miss_words_do_not_link(resolver: rk.Resolver, word: str, case) -> None:
    for text in (case(word), f"the {case(word)} of 2020", f"{case(word)}, {word}"):
        assert links(resolver.parse(text, correct_spelling=True)) == []


@pytest.mark.parametrize(
    "text",
    ["Nigerian exports", "the Gambian coast", "South Korean firms", "Columbia"],
)
def test_adjectives_and_other_names_do_not_link(
    resolver: rk.Resolver, text: str
) -> None:
    assert links(resolver.parse(text, correct_spelling=True)) == []


def test_short_words_and_shared_corrections_are_left_alone(
    resolver: rk.Resolver,
) -> None:
    # "itlay" is too short; "austrlia" is one edit from two countries.
    assert links(resolver.parse("itlay austrlia", correct_spelling=True)) == []


def test_exact_mention_wins_over_a_longer_correction(resolver: rk.Resolver) -> None:
    result = resolver.parse("Republc of Kenya", correct_spelling=True)
    assert links(result) == [("Kenya", "country/KEN", False)]


def test_misspelt_word_inside_an_exact_name_is_left_alone() -> None:
    countries = Path(str(resources.files("resolvekit"))) / "_data/geo/countries"
    with (
        rk.Resolver.from_records(
            [{"id": "x1", "name": "Bangladseh Tea Board"}],
            domain="org",
            name="name",
            id="id",
            cache=False,
            warm=False,
        ) as own,
        rk.Resolver.from_datapacks(
            datapack_paths=[countries, own._selection.bases[0].load_path], warm=False
        ) as both,
    ):
        result = both.parse("The Bangladseh Tea Board met", correct_spelling=True)
        assert [e.surface for e in result] == ["Bangladseh Tea Board"]
        assert not result[0].is_spelling_correction


def test_name_of_another_type_blocks_a_correction(resolver: rk.Resolver) -> None:
    index = spelling.build_or_get_index(
        store=resolver._runner.store_for_domain("geo"),
        profile=resolver._parse_policy_for("geo").profile,
        pack_id="geo",
        entity_types=frozenset({"geo.country"}),
        data_version_summary="test",
    )
    text = "Germny Tanznia"
    assert [c.surface for c in index.find(text)] == ["Germny", "Tanznia"]
    assert [c.surface for c in index.find(text, taken=[(0, 6)])] == ["Tanznia"]


def test_entity_types_without_countries_disable_corrections(
    resolver: rk.Resolver,
) -> None:
    for kind, expected in (("geo.region", 0), ("geo.country", 1)):
        context = ResolutionContext(entity_types=frozenset({kind}))
        result = resolver.parse("Bangladseh", context=context, correct_spelling=True)
        assert len(result) == expected


def test_context_and_threshold_apply_to_corrections(resolver: rk.Resolver) -> None:
    strict = resolver.parse("Bangladseh", correct_spelling=True, min_score=0.999)
    assert links(strict) == []
    assert [d.reason for d in strict.dropped_spans] == ["below_threshold"]


@pytest.mark.parametrize(
    ("text", "options"),
    [("Bangladseh", {"correct_spelling": True}), ("Turkiye", {"include_nil": True})],
)
def test_unconfirmed_corrections_are_reported(
    resolver: rk.Resolver, monkeypatch: pytest.MonkeyPatch, text: str, options: Any
) -> None:
    kenya = resolver.resolve("Kenya")
    monkeypatch.setattr(resolver, "_resolve_one", lambda *_, **__: kenya)
    result = resolver.parse(text, **options)
    assert links(result) == []
    assert [d.reason for d in result.dropped_spans] == ["spelling_unconfirmed"]


def test_pivot_and_bulk_rows(resolver: rk.Resolver) -> None:
    result = resolver.parse_bulk(
        values=["Germny", None, "Kenya, Bangladseh"], to="iso3", correct_spelling=True
    )
    assert [(e.row_idx, e.output) for e in result] == [
        (0, "DEU"),
        (2, "KEN"),
        (2, "BGD"),
    ]


def test_frame_always_marks_corrections(resolver: rk.Resolver) -> None:
    pytest.importorskip("pandas")
    column = "is_spelling_correction"
    frame = resolver.parse("Kenya, Turkiye").to_dataframe()
    assert frame[column].tolist() == [False, True]
    frame = resolver.parse("Kenya, Germny", correct_spelling=True).to_dataframe()
    assert frame[column].tolist() == [False, True]
    assert resolver.parse("nothing").to_dataframe().columns[-1] == column


def test_repr_shows_whether_the_surface_is_a_correction(resolver: rk.Resolver) -> None:
    [plain] = resolver.parse("Kenya")
    [asked] = resolver.parse("Kenya", correct_spelling=True)
    [unaccented] = resolver.parse("Turkiye")
    assert repr(plain) == repr(asked)
    assert "is_spelling_correction=False" in repr(plain)
    assert "is_spelling_correction=True" in repr(unaccented)


def test_module_level_functions_pass_the_option_on(resolver: rk.Resolver) -> None:
    with rk.override(resolver):
        assert len(rk.parse("Germny", correct_spelling=True)) == 1
        assert len(rk.parse_bulk(values=["Germny"], correct_spelling=True)) == 1


def test_index_is_shared_and_released_on_close() -> None:
    before = len(spelling._INDEX_CACHE)
    with rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False) as opened:
        opened.parse("Germny", correct_spelling=True)
        opened.parse("Tanznia", correct_spelling=True)
        assert len(spelling._INDEX_CACHE) == before + 1
    assert len(spelling._INDEX_CACHE) == before


def test_a_resolver_dropped_without_close_frees_its_store() -> None:
    opened = rk.Resolver.from_modules(module_ids=["geo.countries"], warm=False)
    assert len(opened.parse("Kenya and Germny", correct_spelling=True)) == 2
    store = weakref.ref(opened._runner.store_for_domain("geo"))
    del opened
    gc.collect()
    assert store() is None


def test_timeout_keeps_what_was_found(
    resolver: rk.Resolver, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The budget runs out after the exact mentions, while the index is built."""
    late = 0.0
    build = spelling.build_or_get_index

    def slow_build(**kwargs: Any) -> spelling.SpellingIndex:
        nonlocal late
        late = 3600.0
        return build(**kwargs)

    monkeypatch.setattr(spelling, "build_or_get_index", slow_build)
    monkeypatch.setattr(
        engine, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + late)
    )
    result = resolver.parse("Kenya and Germny", correct_spelling=True, timeout=60)
    assert result.timed_out
    assert links(result) == [("Kenya", "country/KEN", False)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Domincan Republic; Dominican Republc",
            ["Domincan Republic", "Dominican Republc"],
        ),
        ("He is united. Statse of play", []),
        ("Untied, Kingdom", []),
        ("St. Vincnt and the Grenadines", ["St. Vincnt and the Grenadines"]),
        ("Untied\n\nKingdom", []),
        ("Untied-Kingdom", ["Untied-Kingdom"]),
        ("Tanznia/Germny", ["Tanznia", "Germny"]),
    ],
)
def test_a_correction_stays_inside_one_phrase(
    resolver: rk.Resolver, text: str, expected: list[str]
) -> None:
    found = resolver.parse(text, correct_spelling=True)
    assert [e.surface for e in found if e.is_spelling_correction] == expected


def test_misspelt_region_is_not_the_country_in_its_name() -> None:
    with rk.Resolver.auto(warm=False) as auto:
        for text in ("Northern Irelnd (UK)", "growth in Latin Amerca"):
            assert links(auto.parse(text, correct_spelling=True)) in (
                [],
                [("UK", "country/GBR", False)],
            )
        [entity] = auto.parse("trade with Irelnd", correct_spelling=True)
        assert entity.entity_id == "country/IRL"


def test_exclusions_are_sorted_and_each_one_is_needed(resolver: rk.Resolver) -> None:
    """A word belongs in the file only while it is within reach of a name."""
    path = resources.files("resolvekit").joinpath(
        "_data/parse/spelling_exclusions.json"
    )
    terms = json.loads(path.read_text(encoding="utf-8"))["terms"]
    assert terms == sorted(set(terms))

    policy = resolver._parse_policy_for("geo")
    index = spelling.SpellingIndex(
        store=resolver._runner.store_for_domain("geo"),
        profile=policy.profile,
        entity_types=policy.spelling_types,
        exclusions=(),
    )
    unneeded = [
        term
        for term in terms
        if term not in {c.text_norm for c in index.candidates(term)}
    ]
    assert not unneeded, (
        "rerun scripts/data_maintenance/build_spelling_exclusions.py; "
        f"no longer near a country name: {unneeded}"
    )


def test_every_reviewed_text_is_shipped() -> None:
    root = Path(__file__).parents[2]
    review = json.loads(
        (
            root / "scripts/data_maintenance/snapshots/spelling_exclusions_review.json"
        ).read_text(encoding="utf-8")
    )
    shipped = json.loads(
        (root / "src/resolvekit/_data/parse/spelling_exclusions.json").read_text(
            encoding="utf-8"
        )
    )
    assert set(review["other_meanings"]) <= set(shipped["terms"])
    assert set(review["unaccented"]) <= set(shipped["unaccented"])
    assert set(review["name_words"]) <= set(shipped["name_words"]["words"])
    assert set(review["place_words"]) == set(shipped["place_words"])
    assert shipped["unaccented"] == sorted(set(shipped["unaccented"]))


def test_name_words_list_the_current_holders_of_each_name() -> None:
    """An entity missing here would link the ordinary word in any capitals."""
    from scripts.data_maintenance.build_spelling_exclusions import organization_names

    stored = [organization_names(domain) for domain in ("geo", "org")]
    words = spelling.load_word_lists().name_words
    assert words == {
        word: frozenset().union(*(names.get(word, ()) for names in stored))
        for word in words
    }, "rerun scripts/data_maintenance/build_spelling_exclusions.py"


# Names typed without their accents, found without correct_spelling.

_PLACES = {
    "lodz": "Łódź",
    "tromso": "Tromsø",
    "accented": "Källby",
    "plain": "Kallby",
    "long": "Kallby Södra",
    "cad": "Çad",
    "mont": "Mont Bélier",
    "noir": "Belier Noir",
    "word": "Placé",
}
_ORGS = {
    "bank": "Société de Banque Générale",
    "fund": "Lodz Fund",
    "namesake": "Tromso",
    "polish": "Łęć Żółć",
}


def _open(domain: str, names: dict[str, str], **options: Any) -> rk.Resolver:
    return rk.Resolver.from_records(
        [{"id": id_, "name": name} for id_, name in names.items()],
        domain=domain,
        id="id",
        name="name",
        cache=False,
        warm=False,
        **options,
    )


@pytest.fixture(scope="module")
def places() -> Iterator[rk.Resolver]:
    with _open("geo", _PLACES) as opened:
        yield opened


@pytest.fixture(scope="module")
def places_and_orgs(places: rk.Resolver) -> Iterator[rk.Resolver]:
    with (
        _open("org", _ORGS) as orgs,
        rk.Resolver.from_datapacks(
            datapack_paths=[r._selection.bases[0].load_path for r in (places, orgs)],
            warm=False,
        ) as opened,
    ):
        yield opened


def test_region_beats_the_agency_listed_under_its_name() -> None:
    governments = Path(str(resources.files("resolvekit"))) / "_data/org/governments"
    regions = [
        {"id": "cyp", "name": "Cyprus", "kind": "geo.admin1"},
        {"id": "tur", "name": "Türkiye", "kind": "geo.admin1"},
        {"id": "own", "name": "Ownland", "kind": "geo.admin1"},
    ]
    with (
        rk.Resolver.from_records(
            regions,
            domain="geo",
            id="id",
            name="name",
            entity_type="kind",
            cache=False,
            warm=False,
        ) as places,
        rk.Resolver.from_datapacks(datapack_paths=[governments], warm=False) as base,
        base.augment(
            [{"oecd:agency": "CYP:1", "alias": "Ownland"}],
            link_on=["oecd:agency"],
            add_aliases="alias",
            cache=False,
        ) as named,
    ):
        selection = named._selection
        packs = [
            places._selection.bases[0],
            *selection.bases,
            *selection.overlays,
        ]
        with rk.Resolver.from_datapacks(
            datapack_paths=[pack.load_path for pack in packs], warm=False
        ) as opened:
            assert links(opened.parse("Cyprus, Türkiye and Turkiye")) == [
                ("Cyprus", "geo/cyp", False),
                ("Türkiye", "geo/tur", False),
                ("Turkiye", "geo/tur", True),
            ]
            # Text in capitals names the organization before the place.
            for rows in (
                opened.parse("CYPRUS").entities,
                [opened.resolve("CYPRUS")],
            ):
                assert [row.entity_id for row in rows] == ["org/oecd:agency:CYP:1"]
            # The caller gave the agency this name on purpose, so either may be meant.
            agency = "org/oecd:agency:CYP:1"
            [own] = opened.parse("Ownland")
            for result in (own.resolution, opened.resolve("Ownland")):
                assert result.is_ambiguous
                listed = {candidate.entity_id for candidate in result.candidates}
                assert listed == {"geo/own", agency}
            assert opened.resolve_id("Cyprus") == "geo/cyp"
            assert links(opened.parse("Cyprus", domain="org")) == [
                ("Cyprus", agency, False)
            ]


def test_unaccented_country_is_marked(resolver: rk.Resolver) -> None:
    text = "From Türkiye and TURKIYE to Republik Osterreich"
    result = resolver.parse(text)
    assert links(result) == [
        ("Türkiye", "country/TUR", False),
        ("TURKIYE", "country/TUR", True),
        ("Republik Osterreich", "country/AUT", True),
    ]
    assert all(text[e.start : e.end] == e.surface for e in result)
    assert links(resolver.parse(text, correct_spelling=True)) == links(result)


@pytest.mark.parametrize(
    "text",
    [
        "She wore a suede jacket.",
        "English was the lingua franca of the meeting.",
        "V. Naipal wrote it",
    ],
)
def test_ordinary_words_are_not_unaccented_names(
    resolver: rk.Resolver, text: str
) -> None:
    assert links(resolver.parse(text)) == []


def test_ordinary_word_needs_its_accents_to_be_a_place(places: rk.Resolver) -> None:
    text = "the place and Placé"
    assert links(places.parse(text)) == [("Placé", "geo/word", False)]
    assert places.resolve_id("Place") == "geo/word"


@pytest.mark.parametrize(
    ("surface", "expected"),
    [
        ("Turkiye", "country/TUR"),
        ("Bresil", "country/BRA"),
        ("Perou", "country/PER"),
        ("Belgica", "country/BEL"),
        ("Guinee", "country/GIN"),
    ],
)
def test_country_spellings_are_not_excluded(
    resolver: rk.Resolver, surface: str, expected: str
) -> None:
    assert links(resolver.parse(f"in {surface}")) == [(surface, expected, True)]


def test_unaccented_place_names(places: rk.Resolver) -> None:
    assert links(places.parse("Lodz, Łódź, Källby, Kallby, Kallby Sodra, Lods")) == [
        ("Lodz", "geo/lodz", True),
        ("Łódź", "geo/lodz", False),
        ("Källby", "geo/accented", False),
        ("Kallby", "geo/plain", False),
        ("Kallby Sodra", "geo/long", True),
    ]
    # Short texts read as codes.
    assert links(places.parse("paid in CAD")) == []


_SCOPED = [
    ("table", "Table", "a", None),
    ("viet", "Viêt Table", "b", None),
    ("aust", "Aust", "a", None),
    ("zeal", "Zeal", "a", None),
    ("both", "Áust and Zeal", "b", None),
    ("lodz", "Łódź", "a", None),
    ("coded", "Other Record", "b", "LODZ"),
    ("twin1", "Émile Works", "a", None),
    ("twin2", "Emilé Works", "a", None),
]
_KINDS = {
    "geo": {"a": "geo.country", "b": "geo.admin1"},
    "org": {"a": "org.company", "b": "org.donor"},
    "custom": {"a": "custom.a", "b": "custom.b"},
}


@pytest.fixture(scope="module", params=sorted(_KINDS))
def scoped(request: pytest.FixtureRequest) -> Iterator[tuple[str, rk.Resolver]]:
    domain = request.param
    records = [
        {"id": id_, "name": name, "kind": _KINDS[domain][kind], "own_code": code}
        for id_, name, kind, code in _SCOPED
    ]
    with rk.Resolver.from_records(
        records,
        domain=domain,
        id="id",
        name="name",
        entity_type="kind",
        codes=["own_code"],
        cache=False,
        warm=False,
    ) as opened:
        yield domain, opened


@pytest.mark.parametrize(
    ("text", "unscoped", "within_a"),
    [
        ("in Viet Table", ["viet"], ["table"]),
        ("in Aust and Zeal", ["both"], ["aust", "zeal"]),
    ],
)
def test_unaccented_name_of_another_type_hides_no_stored_name(
    scoped: tuple[str, rk.Resolver], text: str, unscoped: list[str], within_a: list[str]
) -> None:
    """An unaccented spelling out of scope is never linked, so it hides nothing."""
    domain, resolver = scoped
    accented = text.replace("Viet", "Viêt").replace("Aust", "Áust")
    scope: Any = {"entity_types": [_KINDS[domain]["a"]]}

    def ids(value: str, **options: Any) -> list[str]:
        found = [e.entity_id for e in resolver.parse(value, **options)]
        rows = resolver.parse_bulk(values=[value], **options)
        assert [e.entity_id for e in rows] == found
        return [str(id_).removeprefix(f"{domain}/") for id_ in found]

    assert ids(text) == unscoped
    for options in ({}, {"include_nil": True}, {"correct_spelling": True}):
        assert ids(text, context=scope, **options) == within_a
    assert ids(text.upper(), context=scope) == within_a
    if "Viêt" in accented:
        assert ids(accented, context=scope) == []


def test_unaccented_mention_links_to_the_owner_of_the_name(
    scoped: tuple[str, rk.Resolver],
) -> None:
    domain, resolver = scoped
    if domain != "geo":
        # The text as typed is the code of another record.
        assert resolver.resolve_id("LODZ") == f"{domain}/coded"
    for text in ("LODZ", "Lodz"):
        for options in ({}, {"correct_spelling": True}):
            result = resolver.parse(f"from {text}.", **options)
            assert links(result) == [(text, f"{domain}/lodz", True)]
        resolution = result[0].resolution
        assert resolution is not None
        assert resolution.is_spelling_correction
        assert resolution.explain().entity_id == f"{domain}/lodz"
    other: Any = {"entity_types": [_KINDS[domain]["b"]]}
    assert links(resolver.parse("from Lodz.", context=other)) == []


def test_unaccented_name_of_two_records_is_ambiguous(
    scoped: tuple[str, rk.Resolver],
) -> None:
    domain, resolver = scoped
    owners = {f"{domain}/twin1", f"{domain}/twin2"}
    [entity] = resolver.parse("by Emile Works")
    assert (entity.entity_id, entity.status) == (None, "ambiguous")
    assert entity.resolution is not None
    assert {c.entity_id for c in entity.resolution.candidates} == owners

    strict = resolver.parse("by Emile Works", min_score=0.999)
    assert links(strict) == []
    assert [d.reason for d in strict.dropped_spans] == ["below_threshold"]


def test_unaccented_name_of_a_closed_organization_finds_its_successor(
    tmp_path: Path,
) -> None:
    pack = tmp_path / "pack"
    with _open("org", {"old": "Agencé Élan", "new": "Horizon"}) as built:
        shutil.copytree(built._selection.bases[0].load_path, pack)
    with closing(sqlite3.connect(pack / "entities.sqlite")) as db, db:
        db.execute(
            "UPDATE entities SET valid_until = '2020-01-01' WHERE entity_id = 'org/old'"
        )
        db.execute(
            "INSERT INTO relations (entity_id, relation_type, target_id)"
            " VALUES ('org/old', 'succeeded_by', 'org/new')"
        )
    with rk.Resolver.from_datapacks(datapack_paths=[pack], warm=False) as resolver:
        for year, expected in (("2019", "org/old"), ("2021", "org/new")):
            result = resolver.parse("Agence Elan", context={"as_of": f"{year}-01-01"})
            assert links(result) == [("Agence Elan", expected, True)]


def test_organization_names_are_found_without_accents(
    places_and_orgs: rk.Resolver,
) -> None:
    text = "loans from Societe de Banque Generale and LEC ZOLC to Lodz"
    assert links(places_and_orgs.parse(text)) == [
        ("Societe de Banque Generale", "org/bank", True),
        ("LEC ZOLC", "org/polish", True),
        ("Lodz", "geo/lodz", True),
    ]
    assert links(places_and_orgs.parse(text, domain="geo")) == [
        ("Lodz", "geo/lodz", True)
    ]


def test_the_form_of_an_apostrophe_or_dash_is_no_misspelling() -> None:
    names = [
        "O\u2019Brien Holdings",
        "Acme \u2013 North",
        "Côte d\u2019Or",
        "O'Neil Ltd",
    ]
    with rk.Resolver.from_records([{"name": n} for n in names], name="name") as own:
        text = "O'Brien Holdings, Acme - North, Côte d'Or and Cote d'Or"
        assert links(own.parse(text)) == [
            ("O'Brien Holdings", "custom/0", False),
            ("Acme - North", "custom/1", False),
            ("Côte d'Or", "custom/2", False),
            ("Cote d'Or", "custom/2", True),
        ]
        text = "O\u2019Neil Ltd, Acme \u2014 North and Cote d\u2019Or"
        assert links(own.parse(text)) == [
            ("O\u2019Neil Ltd", "custom/3", False),
            ("Acme \u2014 North", "custom/1", False),
            ("Cote d\u2019Or", "custom/2", True),
        ]


@pytest.mark.parametrize(
    ("names", "text"),
    [
        (("Acme \u2013 North", "Acme \u2014 North"), "Acme - North"),
        (("Côte d\u2019Or", "Cote d\u2019Or"), "Cote d'Or"),
    ],
)
def test_names_that_differ_in_punctuation_are_ambiguous(
    names: tuple[str, str], text: str
) -> None:
    with _open("geo", dict(zip("ab", names, strict=True))) as own:
        assert [(e.surface, e.status) for e in own.parse(text)] == [(text, "ambiguous")]


def test_stored_name_wins_over_an_unaccented_one(places_and_orgs: rk.Resolver) -> None:
    text = "the Lodz Fund visited Tromso and Lodz"
    assert links(places_and_orgs.parse(text)) == [
        ("Lodz Fund", "org/fund", False),
        ("Tromso", "org/namesake", False),
        ("Lodz", "geo/lodz", True),
    ]


def test_stored_name_wins_unless_part_of_the_unaccented_one(
    places: rk.Resolver,
) -> None:
    assert links(places.parse("at Mont Belier Noir and Mont Belier")) == [
        ("Belier Noir", "geo/noir", False),
        ("Mont Belier", "geo/mont", True),
    ]
    # "Kallby" is a stored name too.
    result = places.parse("in Kallby Sodra")
    assert links(result) == [("Kallby Sodra", "geo/long", True)]
    assert result.dropped_spans == []


def test_timeout_keeps_the_rows_already_read(
    places_and_orgs: rk.Resolver, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The budget runs out while the names of the second row are searched."""
    late = 0.0
    find = PackAutomaton.find
    searches = 0

    def slow_find(self: PackAutomaton, *args: Any, **kwargs: Any) -> Any:
        nonlocal late, searches
        searches += 1
        late = 3600.0 if searches == 3 else 0.0
        return find(self, *args, **kwargs)

    monkeypatch.setattr(PackAutomaton, "find", slow_find)
    monkeypatch.setattr(
        engine, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + late)
    )
    rows = ["Kallby Sodra", "Societe de Banque Generale"]
    result = places_and_orgs.parse_bulk(values=rows, timeout=60)
    assert result.timed_out
    assert links(result) == [("Kallby Sodra", "geo/long", True)]


def test_a_domain_named_twice_is_read_once(places: rk.Resolver) -> None:
    text = "Kallby Sodra and Kallby"
    twice, once = (places.parse(text, domain=d) for d in (["geo", "geo"], "geo"))
    assert links(twice) == links(once)
    assert links(once) == [
        ("Kallby Sodra", "geo/long", True),
        ("Kallby", "geo/plain", False),
    ]


@pytest.mark.parametrize("domain", ["geo", "org", "custom"])
def test_unconfirmed_spelling_leaves_the_stored_name(domain: str) -> None:
    """Without inexact matching, the longer name cannot be confirmed."""
    with _open(domain, _PLACES, capabilities=[ExactMatching()]) as strict:
        result = strict.parse("in Kallby Sodra")
        assert links(result) == [("Kallby", f"{domain}/plain", False)]
        assert [d.surface for d in result.dropped_spans] == ["Kallby Sodra"]
