"""parse(correct_spelling=True): misspelt country names in free text."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from importlib import resources
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import resolvekit as rk
from resolvekit.core.model.query import ResolutionContext
from resolvekit.core.parse import engine, spelling
from resolvekit.core.parse.result import ParsedEntity, ParseResult
from resolvekit.core.registry.parsing import parse_policy_for

pytest.importorskip("ahocorasick_rs")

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
    assert entity.confidence is not None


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
        store=resolver.store_for("geo"),
        profile=parse_policy_for(resolver, "geo").profile,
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
    strict = resolver.parse(
        "Bangladseh", correct_spelling=True, confidence_threshold=0.999
    )
    assert links(strict) == []
    assert [d.reason for d in strict.dropped_spans] == ["below_threshold"]


def test_unconfirmed_corrections_are_reported(
    resolver: rk.Resolver, monkeypatch: pytest.MonkeyPatch
) -> None:
    kenya = resolver.resolve("Kenya", as_result=True)
    monkeypatch.setattr(resolver, "_resolve_one", lambda *_, **__: kenya)
    result = resolver.parse("Bangladseh", correct_spelling=True)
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


def test_frame_marks_corrections_only_when_asked(resolver: rk.Resolver) -> None:
    pytest.importorskip("pandas")
    column = "is_spelling_correction"
    assert column not in resolver.parse("Kenya").to_dataframe().columns
    frame = resolver.parse("Kenya, Germny", correct_spelling=True).to_dataframe()
    assert frame[column].tolist() == [False, True]
    empty = resolver.parse("nothing", correct_spelling=True).to_dataframe()
    assert empty.columns[-1] == column


def test_repr_is_the_same_with_and_without_the_option(resolver: rk.Resolver) -> None:
    [plain] = resolver.parse("Kenya")
    [asked] = resolver.parse("Kenya", correct_spelling=True)
    assert repr(plain) == repr(asked)
    assert ParsedEntity.__dataclass_fields__["is_spelling_correction"].default is False


def test_module_level_functions_pass_the_option_on(resolver: rk.Resolver) -> None:
    with rk.override(resolver):
        assert len(rk.parse("Germny", correct_spelling=True)) == 1
        assert len(rk.parse_bulk(values=["Germny"], correct_spelling=True)) == 1


def test_index_is_shared_and_released_on_close() -> None:
    before = len(spelling._INDEX_CACHE)
    with rk.Resolver.from_modules(module_ids=["geo.countries"]) as opened:
        opened.parse("Germny", correct_spelling=True)
        opened.parse("Tanznia", correct_spelling=True)
        assert len(spelling._INDEX_CACHE) == before + 1
    assert len(spelling._INDEX_CACHE) == before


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

    policy = parse_policy_for(resolver, "geo")
    index = spelling.SpellingIndex(
        store=resolver.store_for("geo"),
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
    terms = json.loads(
        (root / "src/resolvekit/_data/parse/spelling_exclusions.json").read_text(
            encoding="utf-8"
        )
    )["terms"]
    assert set(review["other_meanings"]) <= set(terms)


def test_name_words_list_the_current_holders_of_each_name() -> None:
    """An entity missing here would link the ordinary word in any capitals."""
    from scripts.data_maintenance.build_spelling_exclusions import organization_names

    stored = organization_names()
    words = {word: sorted(ids) for word, ids in spelling.name_words().items()}
    assert words == {word: stored.get(word) for word in words}, (
        "rerun scripts/data_maintenance/build_spelling_exclusions.py"
    )
