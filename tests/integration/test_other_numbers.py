"""A text with another number or direction than a record does not name the record."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from resolvekit import Resolver, ResolverSpec
from resolvekit.specs import Modules, RecordSource
from resolvekit.types import ReasonCode, ResolutionStatus

NAMES = [
    "Ward 3 Clinic",
    "Ward 11 Clinic",
    "Amoxicillin 500mg",
    "Paracetamol 250mg",
    "Heparin 0.5ml",
    "Digoxin 125mg",
    "Phase II Trial",
    "Riverside Hospital",
    "South Quay Surgery",
    "West Lodge, West Bay",
    "Southeast Laboratory",
    "Dispensaire du Nord",
    "Wing E North Block",
]


@pytest.fixture(scope="module", params=["alone", "with places"])
def resolver(request: pytest.FixtureRequest) -> Iterator[Resolver]:
    records = RecordSource("records", name="name", aliases="aliases")
    shipped = Modules(["geo.countries", "org.institutions"])
    sources = [records] if request.param == "alone" else [shipped, records]
    inputs = {
        "records": [
            {"name": name, "aliases": f"Record of {name.split()[-1]}"} for name in NAMES
        ]
    }
    with Resolver.from_spec(ResolverSpec(sources=sources), inputs=inputs) as opened:
        yield opened


@pytest.mark.parametrize(
    ("text", "nearest"),
    [
        ("Ward 4 Clinic", "Ward 3 Clinic"),
        ("Ward 1", "Ward 11 Clinic"),
        ("Amoxicillin 250mg", "Amoxicillin 500mg"),
        ("Heparin 5ml", "Heparin 0.5ml"),
        ("Digoxin 0,125mg", "Digoxin 125mg"),
        ("Phase III Trial", "Phase II Trial"),
        ("North Quay Surgery", "South Quay Surgery"),
        # The other "West" stays.
        ("East Lodge, West Bay", "West Lodge, West Bay"),
        ("Southwest Laboratory", "Southeast Laboratory"),
        ("Dispensaire du Sud", "Dispensaire du Nord"),
        ("N Quay Surgery", "South Quay Surgery"),
    ],
)
def test_another_number_or_direction_is_no_match(
    resolver: Resolver, text: str, nearest: str
) -> None:
    result = resolver.resolve(text)
    other_number = any(char.isdigit() for char in nearest) or "Phase" in text
    reason = "OTHER_NUMBER" if other_number else "OTHER_DIRECTION"
    assert result.status is ResolutionStatus.NO_MATCH
    assert result.reasons == (ReasonCode[reason],)
    assert result.candidates[0].canonical_name == nearest
    assert resolver.resolve_id(text, on_ambiguous="best") is None
    assert resolver.bulk([text], to="name", on_no_match="null") == [None]
    assert resolver.snap(query=text, candidates=NAMES) is None
    # A search box still offers the record.
    assert nearest in [s.canonical_name for s in resolver.suggest(text)]


@pytest.mark.parametrize(
    ("text", "name"),
    [
        # The other ward is no rival.
        ("Ward 3 Clnic", "Ward 3 Clinic"),
        ("Ward 03 Clinic", "Ward 3 Clinic"),
        ("Amoxicilin 500 mg", "Amoxicillin 500mg"),
        ("Heparin 0.50ml", "Heparin 0.5ml"),
        ("Heparin 0,5ml", "Heparin 0.5ml"),
        ("Heparin .5ml", "Heparin 0.5ml"),
        ("Phase 2 Trial", "Phase II Trial"),
        # A number that replaces none may be a footnote.
        ("Riverside Hospital 2", "Riverside Hospital"),
        ("South Quay Surgry", "South Quay Surgery"),
        ("South-East Laboratry", "Southeast Laboratory"),
        # "est" is "east" in French, and here "West" cut short.
        ("est Lodge, West Bay", "West Lodge, West Bay"),
        # "E" is a point of the compass in both.
        ("Wing E Nroth Block", "Wing E North Block"),
    ],
)
def test_the_same_number_or_direction_still_matches(
    resolver: Resolver, text: str, name: str
) -> None:
    assert resolver.resolve(text, to="name") == name
    assert resolver.snap(query=text, candidates=NAMES) == name


@pytest.mark.parametrize("text", ["xx-ı yy", "ıs. Foo", "Cook İs. Land", "Foo İ"])  # noqa: RUF001
def test_letters_that_only_resemble_a_roman_numeral_are_text(
    resolver: Resolver, text: str
) -> None:
    assert resolver.resolve(text).status is ResolutionStatus.NO_MATCH
    assert resolver.bulk([text], to="name", on_no_match="null") == [None]
