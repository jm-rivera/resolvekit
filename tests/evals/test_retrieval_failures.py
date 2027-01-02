"""Failures to read the names of a domain remain visible to strict evaluation."""

import pytest

from resolvekit import Resolver
from resolvekit.capabilities import DefaultMatching, FuzzyMatching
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


def _break(store, monkeypatch):
    """Let the names of a store be unreadable."""
    attempts = []

    def fail():
        attempts.append(1)
        raise OSError("the names could not be read")

    monkeypatch.setattr(store, "name_source", None)  # no index from an earlier run
    monkeypatch.setattr(store, "all_entity_ids", fail)
    return attempts


def test_failed_name_read_is_retried_without_caching_a_no_match(monkeypatch):
    checks = Dataset(cases=[Case("Weather balloon", expected=NoMatch(), id="masked")])
    with _companies([FuzzyMatching()]) as resolver:
        store = resolver._runner.store_for_domain("custom")
        with monkeypatch.context() as scoped:
            attempts = _break(store, scoped)
            with pytest.raises(ResolutionError) as raised:
                resolver.resolve_id("Weather balloon")
            assert isinstance(raised.value.__cause__, OSError)
            report = checks.evaluate(resolver)
            assert len(attempts) == 2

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


def test_unreadable_names_of_one_domain_keep_the_answer_of_another(monkeypatch):
    expected = Resolved(pack_id="geo", entity_id="country/BFA")
    checks = Dataset(cases=[Case("Burkina Faso", expected=expected, id="partial")])
    with Resolver.auto(warm=False) as resolver:
        _break(resolver._runner.store_for_domain("org"), monkeypatch)
        report = checks.evaluate(resolver)
    [row] = report.rows
    assert row.observed.identity == expected
    assert row.observed.pack_failures == (("org", ("internal_error",)),)
    with pytest.raises(IncompleteEvidenceError, match=r"partial.*org.*internal_error"):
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
