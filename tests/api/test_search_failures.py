"""A search that failed in part is an error where nothing matched."""

import gc
import sqlite3
import weakref
from dataclasses import dataclass

import pytest

from resolvekit import Resolver
from resolvekit._core._retrieval_health import record_retrieval_failure
from resolvekit._core.model import ReasonCode, ResolutionStatus
from resolvekit._core.store import sqlite as sqlite_store
from resolvekit.capabilities import (
    Candidate,
    Capability,
    DefaultMatching,
    FuzzyMatching,
    Match,
    Reject,
)
from resolvekit.errors import ResolutionError

UNKNOWN = "Weather balloon"
ASTER = "company/A17"


@pytest.fixture
def broken(monkeypatch):
    _break(monkeypatch)


def _break(monkeypatch):
    """Make SQLite refuse every full-text search, as for a damaged index."""
    for name in ("escape_fts5_query", "escape_fts5_query_tokens"):
        monkeypatch.setattr(sqlite_store, name, lambda *_, **__: '"')


@pytest.fixture
def companies():
    with _companies() as resolver:
        yield resolver


def _companies(*own, matching=None):
    return Resolver.from_records(
        [
            {"key": "A17", "name": "Aster Marine"},
            {"key": "B28", "name": "Beetle Tools"},
        ],
        id="key",
        name="name",
        namespace="company",
        warm=False,
        capabilities=[matching or DefaultMatching(), *own],
    )


@dataclass(frozen=True)
class Known(Capability):
    """Names the entity of each text in a register."""

    register: dict[str, str]

    def match(self, question):
        if known := self.register.get(question.text):
            return Match(id=known)
        return None


@dataclass(frozen=True)
class Suggested(Capability):
    """Suggests the entity of each text in a register, as accepted."""

    register: dict[str, str]

    def search(self, question):
        if known := self.register.get(question.text):
            return [Candidate(id=known, score=0.8, accept=True)]
        return []


class Refuse(Capability):
    """Rejects every text."""

    def match(self, question):
        return Reject()


def test_an_unmatched_text_is_an_error(companies, monkeypatch):
    with monkeypatch.context() as patch:
        _break(patch)
        result = companies.resolve(UNKNOWN)
        assert result.status is ResolutionStatus.ERROR
        assert result.reasons == (ReasonCode.STORE_ERROR,)
        assert result.explain().status is ResolutionStatus.ERROR
        assert "store_error" in result._repr_html_()

        for lookup in (
            lambda: companies.resolve_id(UNKNOWN),
            lambda: companies.resolve(UNKNOWN, to="name"),
            lambda: companies.entity(UNKNOWN),
            lambda: companies.bulk(values=[UNKNOWN], to="name"),
            lambda: companies.snap(query=UNKNOWN, candidates=[ASTER]),
        ):
            with pytest.raises(ResolutionError, match="store_error") as raised:
                lookup()
            assert isinstance(raised.value.__cause__, sqlite_store.sqlite3.Error)
        rows = ["Aster Marine", UNKNOWN]
        for on_error, last in (("null", None), ("keep", UNKNOWN)):
            assert companies.bulk(values=rows, to="name", on_error=on_error) == [
                "Aster Marine",
                last,
            ]
    # The failure was not cached.
    assert companies.resolve(UNKNOWN).status is ResolutionStatus.NO_MATCH
    assert companies.snap(query=UNKNOWN, candidates=[ASTER]) is None


def test_a_match_keeps_its_status(companies, broken):
    for text in ("Aster Marine", "Aster Marin"):
        assert companies.resolve_id(text) == ASTER
        assert companies.snap(query=text, candidates=[ASTER]) == ASTER
    assert [hit.entity_id for hit in companies.parse("Aster Marine sails")] == [ASTER]


def test_a_damaged_index_leaves_the_other_searches(monkeypatch, tmp_path):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    with _companies() as resolver:
        [path] = tmp_path.rglob("*.sqlite")
        path.chmod(0o644)
        connection = sqlite3.connect(path)
        connection.execute("DELETE FROM names_fts_data")
        connection.commit()
        connection.close()
        for text in ("Aster Marine", "Aster Marin"):
            assert resolver.resolve_id(text) == ASTER
        assert resolver.resolve(UNKNOWN).reasons == (ReasonCode.STORE_ERROR,)


def test_a_refused_match_is_an_error(companies, broken):
    weak = companies.resolve("Astr Mxrin")
    assert weak.status is ResolutionStatus.ERROR
    assert weak.score is None
    assert [candidate.entity_id for candidate in weak.candidates] == [ASTER]

    assert companies.resolve_id("Aster Marin") == ASTER
    refused = companies.resolve("Aster Marin", min_tier="exact")
    assert refused.status is ResolutionStatus.ERROR
    assert refused.explain().status is ResolutionStatus.ERROR


def test_a_failure_in_one_domain(monkeypatch):
    fault = OSError("disk")

    def interrupted(*_, **__):
        record_retrieval_failure(ReasonCode.STORE_ERROR, error=fault)
        return []

    with Resolver.from_modules(
        module_ids=["geo.countries", "org.institutions"], warm=False
    ) as resolver:
        monkeypatch.setattr(
            resolver._runner.store_for_domain("org"), "search_fulltext", interrupted
        )
        assert resolver.resolve_id("France") == "country/FRA"
        assert resolver.resolve("Zzyzx").reasons == (ReasonCode.STORE_ERROR,)
        with pytest.raises(ResolutionError) as raised:
            resolver.resolve_id("Zzyzx")
        assert raised.value.__cause__ is fault


def test_a_failure_when_a_corrected_word_is_looked_up(monkeypatch):
    fault = OSError("disk")

    with Resolver.auto(domains=["geo"], warm=False) as resolver:
        store = resolver._runner.store_for_domain("geo")
        search = store.search_fulltext
        searched = []

        def interrupted(text, *args, **kwargs):
            """Fail on "atlantic" once the correction to it is made."""
            if text == "atlantic" and text in searched:
                record_retrieval_failure(ReasonCode.STORE_ERROR, error=fault)
                return []
            searched.append(text)
            return search(text, *args, **kwargs)

        monkeypatch.setattr(store, "search_fulltext", interrupted)
        with pytest.raises(ResolutionError) as raised:
            resolver.resolve_id("Atlantis")
        assert raised.value.__cause__ is fault


def test_an_answer_of_a_capability_stands(broken):
    register = {UNKNOWN: ASTER, "Paper kite": "company/none"}
    for own in (Known(register), Suggested(register)):
        with _companies(own) as resolver:
            assert resolver.resolve_id(UNKNOWN) == ASTER
            for text in ("Paper kite", "Tin drum"):
                with pytest.raises(ResolutionError) as raised:
                    resolver.resolve_id(text)
                assert isinstance(raised.value.__cause__, sqlite_store.sqlite3.Error)


def test_a_rejection_stands(broken):
    with _companies(Refuse()) as resolver:
        result = resolver.resolve(UNKNOWN)
        assert result.status is ResolutionStatus.NO_MATCH
        assert result.reasons == (ReasonCode.CAPABILITY_REJECTED,)
        parsed = resolver.parse("Aster Marine sails", include_nil=True)
    assert [span.reason for span in parsed.dropped_spans] == ["capability_rejected"]


@pytest.mark.parametrize("capability", [Known, Suggested])
def test_a_failed_search_in_a_document(monkeypatch, capability):
    def fail(**_):
        raise OSError("unavailable")

    register = {"Aster Marine": ASTER, "Beetle Tools": "company/none"}
    text = "Aster Marine and Beetle Tools"
    with _companies(capability(register), matching=FuzzyMatching()) as resolver:
        store = resolver._runner.store_for_domain("custom")
        monkeypatch.setattr(store, "iter_suggest_names", fail)
        parsed = resolver.parse(text, include_nil=True)
    assert [(hit.surface, hit.entity_id) for hit in parsed.entities] == [
        ("Aster Marine", ASTER)
    ]
    assert [(span.surface, span.reason) for span in parsed.dropped_spans] == [
        ("Beetle Tools", "lookup_failed")
    ]
    # One for each mention.
    assert parsed._pack_failures == (("custom", (ReasonCode.INTERNAL_ERROR,)),) * 2


def test_a_link_below_the_threshold_is_undecided(companies, broken):
    parsed = companies.parse("Aster Marine sails", min_score=1.0, include_nil=True)
    assert not parsed.entities
    assert [span.reason for span in parsed.dropped_spans] == ["lookup_failed"]


def test_failed_suggestions_leave_a_no_match(monkeypatch):
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        asked = []

        def fail(text):
            asked.append(text)
            record_retrieval_failure()
            return []

        for source in resolver._runner._runners["geo"]._sources:
            monkeypatch.setattr(source, "spelling_suggestions", fail)
        assert resolver.resolve("Zzyzx").status is ResolutionStatus.NO_MATCH
        assert asked


def test_a_failed_build_is_named_by_every_later_lookup(monkeypatch, caplog):
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        for source in resolver._runner._runners["geo"]._sources:
            if hasattr(source, "_do_build"):
                monkeypatch.setattr(source, "_do_build", _fail_to_build)
        for _ in range(2):
            with pytest.raises(ResolutionError) as raised:
                resolver.resolve_id("Zzyzx")
            assert isinstance(raised.value.__cause__, OSError)
    assert caplog.text.count("the dictionary could not be read") == 1


def test_a_failed_build_does_not_keep_the_resolver(monkeypatch):
    resolver = Resolver.from_modules(module_ids=["geo.countries"], warm=False)
    for source in resolver._runner._runners["geo"]._sources:
        if hasattr(source, "_do_build"):
            monkeypatch.setattr(type(source), "_do_build", lambda _: _fail_to_build())
    del source
    gc.collect()
    gc.disable()
    try:
        resolver.warm()
        resolver.close()
        alive = weakref.ref(resolver)
        del resolver
        assert alive() is None
    finally:
        gc.enable()


def _fail_to_build():
    raise OSError("the dictionary could not be read")
