"""Partial retrieval failures remain visible to strict evaluation."""

import pytest

from resolvekit import Resolver
from resolvekit.capabilities import DefaultMatching, FullTextSearch, FuzzyMatching
from resolvekit.errors import ResolutionError
from resolvekit.evals import (
    Case,
    Dataset,
    IncompleteEvidenceError,
    NoMatch,
    Resolved,
    Status,
)


def _companies(capabilities):
    return Resolver.from_records(
        [{"key": "A17", "name": "Aster Marine"}],
        id="key",
        name="name",
        namespace="company",
        capabilities=capabilities,
        warm=False,
        cache=False,
    )


def _interrupt_fts(store, monkeypatch):
    search = store.search_fulltext

    def interrupt(*args, **kwargs):
        connections = list(store._pool._live)
        for conn in connections:
            conn.set_progress_handler(lambda: 1, 1)
        try:
            return search(*args, **kwargs)
        finally:
            for conn in connections:
                conn.set_progress_handler(None, 0)

    monkeypatch.setattr(store, "search_fulltext", interrupt)


def test_failed_fuzzy_name_read_is_retried_without_caching_a_no_match(monkeypatch):
    checks = Dataset(cases=[Case("Weather balloon", expected=NoMatch(), id="masked")])
    with _companies([FuzzyMatching()]) as resolver:
        store = resolver._runner.store_for_domain("custom")
        attempts = 0

        def failed_names(**_kwargs):
            nonlocal attempts
            attempts += 1
            raise OSError("the names could not be read")

        with monkeypatch.context() as scoped:
            scoped.setattr(store, "iter_suggest_names", failed_names)
            with pytest.raises(ResolutionError) as raised:
                resolver.resolve_id("Weather balloon")
            assert isinstance(raised.value.__cause__, OSError)
            report = checks.evaluate(resolver)
            assert attempts == 2

        row = report.rows[0]
        assert row.observed.status is Status.ERROR
        assert row.observed.pack_failures == (("custom", ("internal_error",)),)
        with pytest.raises(
            IncompleteEvidenceError, match=r"masked.*custom.*internal_error"
        ):
            report.assert_passed()

        # The same query must build a healthy index once the store recovers.
        recovered = checks.evaluate(resolver)
        assert not recovered.rows[0].observed.pack_failures
        recovered.assert_passed()


@pytest.mark.parametrize(
    ("capability", "query", "expected", "status"),
    [
        (FullTextSearch(), "Weather balloon", NoMatch(), Status.ERROR),
        (
            DefaultMatching(),
            "Aster Marine",
            Resolved(pack_id="custom", entity_id="company/A17"),
            Status.RESOLVED,
        ),
    ],
)
def test_interrupted_fts_preserves_a_match_and_blocks_strict_gate(
    monkeypatch, capability, query, expected, status
):
    with _companies([capability]) as resolver:
        _interrupt_fts(resolver._runner.store_for_domain("custom"), monkeypatch)
        report = Dataset(cases=[Case(query, expected=expected, id="partial")]).evaluate(
            resolver
        )
    row = report.rows[0]
    assert row.observed.status is status
    assert row.observed.pack_failures == (("custom", ("store_error",)),)
    with pytest.raises(IncompleteEvidenceError, match=r"partial.*custom.*store_error"):
        report.assert_passed()


def test_interrupted_fts_in_one_domain_keeps_the_answer_of_another(monkeypatch):
    expected = Resolved(pack_id="geo", entity_id="country/BFA")
    checks = Dataset(cases=[Case("Burkina Faso", expected=expected, id="partial")])
    with Resolver.auto(warm=False) as resolver:
        _interrupt_fts(resolver._runner.store_for_domain("org"), monkeypatch)
        row = checks.evaluate(resolver).rows[0]
    assert row.observed.identity == expected
    assert row.observed.pack_failures == (("org", ("store_error",)),)


def test_geo_spelling_lookup_errors_remain_visible_to_the_gate(monkeypatch):
    checks = Dataset(cases=[Case("Weather balloon", expected=NoMatch(), id="spelling")])
    with Resolver.from_modules(
        module_ids=["geo.countries"], capabilities=[FuzzyMatching()], warm=False
    ) as resolver:
        sources = resolver._runner._runners["geo"]._sources
        spelling = next(source for source in sources if source.name == "geo_symspell")
        spelling._ensure_built()
        attempts = 0

        def no_lookup(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            raise OSError("the spelling search could not run")

        monkeypatch.setattr(spelling._sym_spell, "lookup", no_lookup)
        report = checks.evaluate(resolver)
        # Both Geo sources use this shared spelling index.
        assert attempts >= 2
    assert report.rows[0].observed.status is Status.ERROR
    assert report.rows[0].observed.pack_failures == (("geo", ("internal_error",)),)
    with pytest.raises(IncompleteEvidenceError, match=r"spelling.*geo.*internal_error"):
        report.assert_passed()


def test_expired_deadline_does_not_skip_an_already_disabled_fuzzy_pool(monkeypatch):
    from types import SimpleNamespace

    from resolvekit._core.engine import runner, suggest_rank
    from resolvekit.evals import SuggestCase

    monkeypatch.setattr(suggest_rank, "FUZZY_AUTO_MAX_NAMES", 0)
    expected = Resolved(pack_id="custom", entity_id="company/A17")
    with _companies([DefaultMatching()]) as resolver:
        resolver.suggest("Aster")
        monkeypatch.setattr(
            runner, "time", SimpleNamespace(monotonic=lambda: float("inf"))
        )
        case = SuggestCase("Aster", expected=[expected], timeout=1)
        Dataset(cases=[case]).evaluate(resolver).assert_passed()
