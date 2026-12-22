"""Labels and cut names that no single stored name contains."""

import time
from collections.abc import Callable, Iterator

import pytest

from resolvekit import Resolver
from resolvekit.core.explain import NullTraceSink
from resolvekit.core.model import (
    GenerationContext,
    NormalizedText,
    Query,
    ResolutionContext,
)
from resolvekit.core.store import EntityStore
from resolvekit.packs.geo.sources import GeoFTSSource
from resolvekit.shared.sources.fts_base import retrieve_labelled


@pytest.fixture(scope="module")
def resolver() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as bundled:
        yield bundled


@pytest.fixture(scope="module")
def store(resolver: Resolver) -> EntityStore:
    return resolver._runner._runners["geo"]._store


def _context(
    store: EntityStore,
    text: str,
    *,
    budget: int = 50,
    deadline: float | None = None,
    allowed: frozenset[str] | None = None,
    retain: Callable[[list[str]], list[str]] | None = None,
) -> GenerationContext:
    return GenerationContext(
        query=Query(
            raw_text=text,
            normalized=NormalizedText(original=text, normalized=text.lower()),
        ),
        context=ResolutionContext(),
        store=store,
        budget=budget,
        trace=NullTraceSink(),
        deadline=deadline,
        allowed_entity_ids=allowed,
        _retain_eligible=retain,
    )


def _found(ctx: GenerationContext) -> set[str]:
    return {evidence.entity_id for evidence in GeoFTSSource().generate(ctx)}


@pytest.mark.parametrize(
    ("label", "entity_id"),
    [
        ("France (FRA)", "country/FRA"),
        ("france (fra)", "country/FRA"),
        ("Kenya (KEN)", "country/KEN"),
        ("Kenya KEN", "country/KEN"),
        ("FRA France", "country/FRA"),
        ("United States (USA)", "country/USA"),
        ("African Union (AU)", "groups/AU"),
        ("United Nations (UN)", "groups/UN"),
        ("North Atlantic Treaty Organization (NATO)", "groups/NATO"),
        ("North Atlantic Treaty Organization (Nato)", "groups/NATO"),
        ("north atlantic treaty organization nato", "groups/NATO"),
        ("OECD Development Assistance Committee (DAC)", "groups/OECD.DAC"),
    ],
)
def test_name_with_its_own_code_resolves(
    resolver: Resolver, label: str, entity_id: str
) -> None:
    assert resolver.resolve_id(label) == entity_id


@pytest.mark.parametrize(
    "label",
    # The United Kingdom has a name containing "Ireland", and Guinea-Bissau one
    # containing "Guinea", but each label pairs two entities.
    ["France (KEN)", "KEN France", "Ireland (GBR)", "Guinea (GNB)"],
)
def test_name_with_the_code_of_another_entity_finds_nothing(
    resolver: Resolver, store: EntityStore, label: str
) -> None:
    ctx = _context(store, label)
    assert retrieve_labelled(ctx, ctx.text_norm) == []
    assert resolver.resolve(label, as_result=True).entity_id is None


@pytest.mark.parametrize(
    ("text", "entity_id"),
    [
        ("Republic of Fra", "country/FRA"),
        ("Republic of Zimb", "country/ZWE"),
        ("the Union of the Como", "country/COM"),
        ("Irl.", "country/IRL"),
        ("Rus.", "country/RUS"),
    ],
)
def test_cut_name_resolves(resolver: Resolver, text: str, entity_id: str) -> None:
    assert resolver.resolve_id(text) == entity_id


@pytest.mark.parametrize("text", ["Tot.", "Uni.", "Mon.", "irl."])
def test_other_short_words_with_a_period_stay_blocked(
    store: EntityStore, text: str
) -> None:
    assert _found(_context(store, text)) == set()


@pytest.mark.parametrize(
    ("text", "entity_id"),
    [
        ("France (FRA)", "country/FRA"),
        ("Republic of Zimb", "country/ZWE"),
        ("Irl.", "country/IRL"),
    ],
)
def test_fallbacks_respect_scope(store: EntityStore, text: str, entity_id: str) -> None:
    assert _found(_context(store, text)) == {entity_id}
    assert _found(_context(store, text, retain=lambda ids: ids)) == {entity_id}
    assert _found(_context(store, text, retain=lambda ids: [])) == set()
    assert _found(_context(store, text, allowed=frozenset({"country/KEN"}))) == set()


@pytest.mark.parametrize("text", ["France (FRA)", "Republic of Zimb"])
def test_fallbacks_stop_when_the_search_used_up_the_deadline(
    store: EntityStore, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    ctx = _context(store, text, deadline=time.monotonic() + 60)

    def slow_search(*args: object, **kwargs: object) -> list[tuple[str, float, int]]:
        ctx.deadline = time.monotonic()
        return []

    monkeypatch.setattr(store, "search_fulltext", slow_search)
    assert GeoFTSSource().generate(ctx) == []


def test_label_works_within_a_closed_candidate_list(store: EntityStore) -> None:
    allowed = frozenset({"country/FRA", "country/KEN"})
    assert _found(_context(store, "France (FRA)", allowed=allowed)) == {"country/FRA"}


def test_full_page_of_out_of_scope_cut_names_is_incomplete(store: EntityStore) -> None:
    ctx = _context(store, "Republic of Mal", budget=1, retain=lambda ids: [])
    assert _found(ctx) == set()
    assert ctx.incomplete
