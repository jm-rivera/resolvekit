"""A text without a match is an error if the names of a domain could not be read."""

import gc
import weakref

import pytest

from resolvekit import Resolver
from resolvekit._core.model import ReasonCode, ResolutionStatus
from resolvekit.errors import ResolutionError

UNKNOWN = "Weather balloon"
ASTER = "company/A17"


def _break(monkeypatch, store):
    """Let the names of a store be unreadable, as on a damaged disk."""

    def fail(*_, **__):
        raise OSError("disk")

    monkeypatch.setattr(store, "name_source", None)  # no index from an earlier run
    monkeypatch.setattr(store, "all_entity_ids", fail)


@pytest.fixture
def companies():
    with _companies() as resolver:
        yield resolver


def _companies():
    return Resolver.from_records(
        [
            {"key": "A17", "name": "Aster Marine"},
            {"key": "B28", "name": "Beetle Tools"},
        ],
        id="key",
        name="name",
        namespace="company",
        warm=False,
    )


def test_an_unmatched_text_is_an_error(companies, monkeypatch):
    with monkeypatch.context() as patch:
        _break(patch, companies._runner.store_for_domain("custom"))
        result = companies.resolve(UNKNOWN)
        assert result.status is ResolutionStatus.ERROR
        assert result.reasons == (ReasonCode.INTERNAL_ERROR,)
        assert result.explain().status is ResolutionStatus.ERROR
        assert "internal_error" in result._repr_html_()

        for lookup in (
            lambda: companies.resolve_id(UNKNOWN),
            lambda: companies.resolve(UNKNOWN, to="name"),
            lambda: companies.entity(UNKNOWN),
            lambda: companies.bulk(values=[UNKNOWN], to="name"),
            lambda: companies.snap(query=UNKNOWN, candidates=[ASTER]),
        ):
            with pytest.raises(ResolutionError, match="internal_error") as raised:
                lookup()
            assert isinstance(raised.value.__cause__, OSError)
        for on_error, last in (("null", None), ("keep", UNKNOWN)):
            assert companies.bulk([UNKNOWN], to="name", on_error=on_error) == [last]
    # The failure was not cached.
    assert companies.resolve(UNKNOWN).status is ResolutionStatus.NO_MATCH
    assert companies.snap(query=UNKNOWN, candidates=[ASTER]) is None


def test_a_failure_in_one_domain(monkeypatch):
    with Resolver.from_modules(
        module_ids=["geo.countries", "org.institutions"], warm=False
    ) as resolver:
        _break(monkeypatch, resolver._runner.store_for_domain("org"))
        assert resolver.resolve_id("France") == "country/FRA"
        assert resolver.resolve("Zzyzx").reasons == (ReasonCode.INTERNAL_ERROR,)
        for _ in range(2):
            with pytest.raises(ResolutionError) as raised:
                resolver.resolve_id("Zzyzx")
            assert isinstance(raised.value.__cause__, OSError)
        parsed = resolver.parse("The World Bank in Kenya", include_nil=True)
    assert [hit.entity_id for hit in parsed.entities] == ["country/KEN"]
    assert [(span.surface, span.reason) for span in parsed.dropped_spans] == [
        ("World Bank", "lookup_failed")
    ]
    assert parsed._pack_failures == (("org", (ReasonCode.INTERNAL_ERROR,)),)


def test_a_failed_read_does_not_keep_the_resolver(monkeypatch, caplog):
    # A record in the log would hold the traceback.
    caplog.set_level("CRITICAL", "resolvekit")
    resolver = _companies()
    _break(monkeypatch, resolver._runner.store_for_domain("custom"))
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
