"""A text with another number than a record does not name the record."""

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
    ],
)
def test_another_number_is_no_match(
    resolver: Resolver, text: str, nearest: str
) -> None:
    result = resolver.resolve(text)
    assert result.status is ResolutionStatus.NO_MATCH
    assert result.reasons == (ReasonCode.OTHER_NUMBER,)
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
    ],
)
def test_the_same_number_still_matches(
    resolver: Resolver, text: str, name: str
) -> None:
    assert resolver.resolve(text, to="name") == name
    assert resolver.snap(query=text, candidates=NAMES) == name
