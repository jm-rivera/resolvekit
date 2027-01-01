"""Names written with their code, such as "France (FRA)", and names cut short."""

from collections.abc import Iterator

import pytest

from resolvekit import Resolver


@pytest.fixture(scope="module")
def resolver() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as bundled:
        yield bundled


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
    resolver: Resolver, label: str
) -> None:
    assert resolver.resolve(label).entity_id is None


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
def test_other_short_words_with_a_period_find_nothing(
    resolver: Resolver, text: str
) -> None:
    assert resolver.resolve_id(text) is None


@pytest.mark.parametrize("text", ["France (FRA)", "Republic of Zimb"])
def test_labels_and_cut_names_respect_the_filters(
    resolver: Resolver, text: str
) -> None:
    assert resolver.resolve_id(text, context={"country": "KE"}) is None
