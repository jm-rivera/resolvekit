"""Capabilities that bring their own methods, and the built-in ones that do."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from resolvekit import Resolver
from resolvekit.capabilities import (
    Capability,
    DefaultMatching,
    Entries,
    Match,
    MatchAttributes,
    SemanticSearch,
)
from resolvekit.core.model import EntityRecord, ReasonCode
from resolvekit.errors import FingerprintError

RECORDS = [
    {"id": "pop", "name": "Total population"},
    {"id": "pop_f", "name": "Total population, female", "sex": "Female"},
    {"id": "pop_m", "name": "Total population, male", "sex": "Male"},
    {"id": "gdp", "name": "Gross domestic product"},
]

# Each group of words is one direction, so words in it mean the same.
_MEANINGS = (
    {"population", "people", "inhabitants"},
    {"female", "women"},
    {"male", "men"},
    {"gross", "domestic", "product", "economy"},
)


class MeaningModel:
    """Counts the words of each meaning in a text."""

    name = "meanings-1"

    def __init__(self) -> None:
        self.embedded: list[str] = []

    def embed(self, texts: list[str], *, kind: str) -> list[list[float]]:
        self.embedded.append(kind)
        return [
            [
                float(sum(word.strip(",") in group for word in text.lower().split()))
                for group in _MEANINGS
            ]
            for text in texts
        ]


def _open(*capabilities: Capability, records: Any = RECORDS) -> Resolver:
    return Resolver.from_records(
        records,
        name="name",
        id="id",
        attrs="rest",
        capabilities=[DefaultMatching(), *capabilities],
    )


class Nicknames(Capability):
    """Proposes one entity by a word that is not in its name."""

    accept_from = 0.5

    def build(self, entries: Entries) -> dict[str, str]:
        ids = dict(entries.names())
        return {"size of the economy": ids["Gross domestic product"]}

    def find(self, texts: list[str], index: dict[str, str]) -> Sequence[list[Match]]:
        return [
            [Match(id=index[text], score=0.8)] if text in index else []
            for text in texts
        ]


@pytest.fixture(autouse=True)
def _own_cache(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))


def test_a_subclass_proposes_entities_from_its_own_index() -> None:
    with _open() as plain, _open(Nicknames()) as resolver:
        assert not plain.resolve("size of the economy").is_resolved
        assert resolver.resolve("size of the economy").entity_id == "custom/gdp"
        found = resolver.bulk(values=["size of the economy", "nothing"])
        assert [result.entity_id for result in found] == ["custom/gdp", None]


def test_semantic_search_finds_names_with_other_words() -> None:
    with _open(SemanticSearch(MeaningModel(), accept_from=0.95)) as resolver:
        assert resolver.resolve("the economy").entity_id == "custom/gdp"
        assert resolver.resolve("inhabitants").entity_id == "custom/pop"
        assert resolver.resolve("weather").entity_id is None


def test_a_saved_index_is_used_again() -> None:
    first, second = MeaningModel(), MeaningModel()
    with _open(SemanticSearch(first, accept_from=0.9)):
        pass
    with _open(SemanticSearch(second, accept_from=0.9)) as resolver:
        assert "document" in first.embedded
        assert "document" not in second.embedded
        assert resolver.resolve("the economy").entity_id == "custom/gdp"
    changed = MeaningModel()
    with _open(SemanticSearch(changed, accept_from=0.9), records=RECORDS[:2]):
        assert "document" in changed.embedded


def test_semantic_search_agrees_with_an_exact_scan_on_many_names() -> None:
    np = pytest.importorskip("numpy")
    vectors = np.random.default_rng(0).normal(size=(5000, 64))
    noisy = vectors[:50] + np.random.default_rng(1).normal(scale=0.2, size=(50, 64))

    class Numbered:
        name = "numbered-1"

        def embed(self, texts: list[str], *, kind: str) -> Any:
            rows = [int(text.split()[-1]) for text in texts]
            return (vectors if kind == "document" else noisy)[rows]

    class Listed:
        def names(self):
            return ((f"name {row}", f"custom/{row}") for row in range(5000))

        def attributes(self):
            return iter(())

    search = SemanticSearch(Numbered(), accept_from=0.5, limit=1)
    found = search.find([f"name {row}" for row in range(50)], search.build(Listed()))
    unit = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
    assert [matches[0].id for matches in found] == [
        f"custom/{row}" for row in (unit @ noisy.T).argmax(axis=0)
    ]


def test_attributes_refuse_a_match_that_the_text_contradicts() -> None:
    """Spelling alone takes one sex for the other."""
    records = [
        {"id": "m", "name": "Literacy, male", "sex": "Male"},
        {"id": "other", "name": "Unrelated thing", "sex": "Female"},
    ]
    text = "Literacy, female"
    with (
        _open(records=records) as plain,
        _open(MatchAttributes(["sex"]), records=records) as resolver,
    ):
        assert plain.resolve(text).entity_id == "custom/m"
        for result in (resolver.resolve(text), resolver.bulk(values=[text])[0]):
            assert result.entity_id is None
            assert result.reasons == (ReasonCode.CONTRADICTED,)


def test_attributes_settle_a_tie_between_similar_names() -> None:
    text = "Totl population, female"
    with _open() as plain, _open(MatchAttributes(["sex"])) as resolver:
        assert plain.resolve(text).is_ambiguous
        result = resolver.resolve(text)
        assert result.entity_id == "custom/pop_f"
        assert result.reasons == (ReasonCode.SUPPORTED,)
        # Nothing in this text tells the candidates apart.
        assert resolver.resolve("Totl population").is_ambiguous


def test_attributes_choose_between_accepted_suggestions() -> None:
    search = SemanticSearch(MeaningModel(), accept_from=0.6)
    text = "female inhabitants"
    with _open(search) as alone, _open(search, MatchAttributes(["sex"])) as both:
        assert alone.resolve(text).is_ambiguous
        assert both.resolve(text).entity_id == "custom/pop_f"


def test_a_contradicted_name_that_equals_the_text_still_resolves() -> None:
    records = [{"id": "a", "name": "Male total", "sex": "Female"}, *RECORDS]
    with _open(MatchAttributes(["sex"]), records=records) as resolver:
        assert resolver.resolve("Male total").entity_id == "custom/a"


def test_a_failing_capability_is_an_error_result() -> None:
    class Broken(Capability):
        def compare(
            self, text: str, entities: Sequence[EntityRecord], index: Any
        ) -> list[int]:
            raise RuntimeError

    with _open(Broken()) as resolver:
        assert resolver.resolve("Total populatio").status.value == "error"
        assert resolver.resolve("Gross domestic product").entity_id == "custom/gdp"


def test_a_fingerprint_does_not_leave_out_a_capability() -> None:
    with _open(MatchAttributes(["sex"])) as resolver, pytest.raises(FingerprintError):
        resolver.fingerprint()


def test_a_capability_is_declared_once_for_a_domain() -> None:
    with pytest.raises(ValueError, match="Duplicate Nicknames"):
        _open(Nicknames(), Nicknames())
