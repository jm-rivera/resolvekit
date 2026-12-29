"""Time budgets of single, bulk and snap calls, and the results they leave."""

import time
import types

import pandas as pd
import pytest

import resolvekit as rk
import resolvekit.pandas
from resolvekit import Crosswalk, ResolutionTimeoutError, Resolver
from resolvekit.core.api import resolver as resolver_module
from resolvekit.core.model import ReasonCode, ResolutionStatus


@pytest.fixture(scope="module")
def resolver():
    with Resolver.auto(warm=False) as instance:
        instance.resolve("France", include_entity=True, as_result=True)
        yield instance


def _decision(result):
    return result.status, result.entity_id, tuple(result.reasons)


def test_decision_inside_budget_survives_slow_hydration(resolver, monkeypatch):
    # The resolver module's clock jumps far past the budget during hydration.
    offset = [0.0]
    monkeypatch.setattr(
        resolver_module,
        "time",
        types.SimpleNamespace(monotonic=lambda: time.monotonic() + offset[0]),
    )
    hydrate = resolver._hydrate

    def slow_hydrate(result, records):
        offset[0] = 1_000.0
        return hydrate(result, records)

    monkeypatch.setattr(resolver, "_hydrate", slow_hydrate)

    result = resolver.resolve("France", include_entity=True, timeout=10, as_result=True)

    assert offset[0] == 1_000.0
    assert result.status is ResolutionStatus.RESOLVED
    assert result.entity_id == "country/FRA"
    assert result.entity is not None


def test_slow_traced_replay_still_explains(resolver, monkeypatch):
    # Every trace event the replay emits moves the clock past the original budget.
    offset = [0.0]
    real_monotonic = time.monotonic
    monkeypatch.setattr(time, "monotonic", lambda: real_monotonic() + offset[0])

    class SlowSink(resolver_module.MemoryTraceSink):
        def emit(self, event):
            offset[0] += 100.0
            super().emit(event)

    result = resolver.resolve("France", timeout=10, as_result=True)
    assert result.status is ResolutionStatus.RESOLVED
    monkeypatch.setattr(resolver_module, "MemoryTraceSink", SlowSink)

    card = result.explain()

    assert offset[0] > 10
    assert _decision(card) == _decision(result)


def test_hydration_timeout_result_explains(resolver, monkeypatch):
    def timed_out_hydrate(result, records):
        raise TimeoutError

    monkeypatch.setattr(resolver, "_hydrate", timed_out_hydrate)

    result = resolver.resolve("France", include_entity=True, timeout=10, as_result=True)
    card = result.explain()

    assert result.reasons == (ReasonCode.TIMEOUT,)
    assert _decision(card) == _decision(result)
    assert card.primary_source == "timeout"


@pytest.mark.parametrize(
    "call",
    [
        lambda r: r.resolve("France", to="iso3", timeout=1e-12),
        lambda r: r.resolve("France", to=["iso3", "name"], timeout=1e-12),
        lambda r: r.to("iso3").resolve("France", timeout=1e-12),
        lambda r: r.resolve_id("France", timeout=1e-12),
        lambda r: r.bulk(values=["France"], timeout=1e-12),
        lambda r: rk.bulk(values=["France"], timeout=1e-12),
        lambda r: r.to("iso3").bulk(values=["France"], timeout=1e-12),
        lambda r: pd.Series(["France"]).resolvekit.bulk(timeout=1e-12),
        lambda r: pd.Series(["France"]).resolvekit.resolve(to="iso3", timeout=1e-12),
        lambda r: r.snap(query="France", candidates=["country/FRA"], timeout=1e-12),
        lambda r: r.snap(query="France", candidates=["France"], timeout=1e-12),
        lambda r: r.snap(
            query="France",
            candidates=["country/FRA"],
            context={"country": "Kenya"},
            timeout=1e-12,
        ),
        lambda r: rk.snap(query="France", candidates=["country/FRA"], timeout=1e-12),
        lambda r: r.to("iso3").snap(
            query="France", candidates=["country/FRA"], timeout=1e-12
        ),
    ],
    ids=[
        "to",
        "chain",
        "view",
        "resolve_id",
        "bulk",
        "module bulk",
        "view bulk",
        "series bulk",
        "series resolve",
        "snap",
        "snap label",
        "snap context",
        "module snap",
        "view snap",
    ],
)
def test_a_timed_out_projection_raises_as_resolve_id_does(resolver, call):
    with rk.override(resolver), pytest.raises(ResolutionTimeoutError) as raised:
        call(resolver)
    assert isinstance(raised.value, TimeoutError)
    assert raised.value.status is ResolutionStatus.ERROR


@pytest.mark.parametrize(
    "call",
    [
        lambda r: r.require_id("France"),
        lambda r: r.groups(member="Kenya"),
        lambda r: r.group("EU").contains("Kenya"),
        lambda r: r.group_of(["KE"], source="World Bank Income groups"),
        lambda r: r.bulk(values=["France"], context={"country": "Kenya"}),
        lambda r: r.snap(
            query="France", candidates=["France"], context={"country": "Kenya"}
        ),
    ],
    ids=["require_id", "groups", "contains", "group_of", "bulk", "snap"],
)
def test_the_default_timeout_raises_the_same_error(call):
    with (
        Resolver.auto(warm=False, default_timeout=1e-12) as resolver,
        pytest.raises(ResolutionTimeoutError),
    ):
        call(resolver)


@pytest.fixture
def clock(monkeypatch):
    """Seconds to add to the real clock."""
    offset = [0.0]
    real_monotonic = time.monotonic
    monkeypatch.setattr(time, "monotonic", lambda: real_monotonic() + offset[0])
    return offset


@pytest.mark.parametrize(
    "context",
    [None, {"entity_types": [["geo.country"]] * 6}],
    ids=["none", "per row"],
)
def test_bulk_rows_share_one_budget(resolver, clock, monkeypatch, context):
    decide = resolver._resolve_flow.decide

    def slow_decide(*args, **kwargs):
        result = decide(*args, **kwargs)
        clock[0] += 40.0
        return result

    monkeypatch.setattr(resolver._resolve_flow, "decide", slow_decide)
    values = ["France", "Kenya", "Peru", "Italy", "France", None]

    def bulk(**options):
        clock[0] = 0.0
        return resolver.bulk(values=values, context=context, timeout=100, **options)

    rows = bulk(on_error="null").source

    # The third row passes the deadline while it is matched.
    assert [row.entity_id for row in rows] == [
        "country/FRA",
        "country/KEN",
        None,
        None,
        "country/FRA",
        None,
    ]
    assert [row.reasons for row in rows[2:4]] == [(ReasonCode.TIMEOUT,)] * 2
    assert rows[3].explain().primary_source == "timeout"
    assert rows[5].status is ResolutionStatus.NO_MATCH
    assert bulk(to="iso3", on_error="keep") == [
        "FRA",
        "KEN",
        "Peru",
        "Italy",
        "FRA",
        None,
    ]
    with pytest.raises(ResolutionTimeoutError):
        bulk()


@pytest.mark.parametrize("context", [None, {"country": "Kenya"}])
def test_bulk_keeps_reviewed_values_when_the_budget_is_spent(resolver, context):
    rows = resolver.bulk(
        values=["Reviewed", "France"],
        context=context,
        crosswalk=Crosswalk.from_dict({"Reviewed": "country/PER"}),
        on_error="null",
        timeout=1e-12,
    ).source
    assert rows[0].entity_id == "country/PER"
    assert rows[1].reasons == (ReasonCode.TIMEOUT,)


def test_a_call_budget_replaces_the_default_timeout():
    with Resolver.auto(warm=False, default_timeout=1e-12) as resolver:
        (row,) = resolver.bulk(values=["France"], timeout=60).source
        assert row.entity_id == "country/FRA"
        assert row.explain().entity_id == "country/FRA"
        (row,) = resolver.bulk(
            values=["France"], context={"country": "Kenya"}, timeout=60
        ).source
        assert row.status is not ResolutionStatus.ERROR
        snap = {"query": "Frnace", "candidates": ["France", "Kenya"]}
        with pytest.raises(ResolutionTimeoutError):
            resolver.snap(**snap)
        assert resolver.snap(**snap, timeout=60) == "country/FRA"


@pytest.mark.parametrize("passes_during", [1, 2])
def test_snap_raises_when_a_search_passes_the_deadline(
    resolver, clock, monkeypatch, passes_during
):
    # An inexact match needs a second search, without the candidate limit.
    detailed = resolver._runner.resolve_detailed
    searches = []

    def slow_detailed(*args, **kwargs):
        result = detailed(*args, **kwargs)
        searches.append(result)
        if len(searches) == passes_during:
            clock[0] = 1_000.0
        return result

    monkeypatch.setattr(resolver._runner, "resolve_detailed", slow_detailed)
    with pytest.raises(ResolutionTimeoutError):
        resolver.snap(query="Frnace", candidates=["country/FRA"], timeout=60)
    assert len(searches) == passes_during


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), True])
def test_bulk_and_snap_reject_an_unusable_timeout(resolver, timeout):
    with pytest.raises(ValueError, match="timeout"):
        resolver.bulk(values=[], timeout=timeout)
    with pytest.raises(ValueError, match="timeout"):
        resolver.snap(query="France", candidates=[], timeout=timeout)
