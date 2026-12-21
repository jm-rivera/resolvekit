"""A call that finishes inside its budget keeps its result, and explains it."""

import time
import types

import pytest

from resolvekit import Resolver
from resolvekit.core.api import resolver as resolver_module
from resolvekit.core.errors_base import ExplainNotAvailableError
from resolvekit.core.model import ReasonCode, ResolutionStatus
from resolvekit.core.model.result import _TIME_BUDGET_REPLAY_HINT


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


@pytest.mark.parametrize(
    ("timeout", "budget_hint"), [(10.0, True), (None, False)], ids=["timed", "untimed"]
)
def test_replay_mismatch_names_the_time_budget(resolver, timeout, budget_hint):
    # A timed call that skipped stages at its deadline records a decision the
    # unbounded replay does not reach; stand in for one with a changed entity.
    original = resolver.resolve("France", timeout=timeout, as_result=True)
    truncated = original.model_copy(update={"entity_id": "country/DEU"})

    with pytest.raises(ExplainNotAvailableError) as exc_info:
        truncated.explain()

    assert (exc_info.value.hint == _TIME_BUDGET_REPLAY_HINT) is budget_hint


def test_hydration_timeout_result_explains(resolver, monkeypatch):
    def timed_out_hydrate(result, records):
        raise TimeoutError

    monkeypatch.setattr(resolver, "_hydrate", timed_out_hydrate)

    result = resolver.resolve("France", include_entity=True, timeout=10, as_result=True)
    card = result.explain()

    assert result.reasons == (ReasonCode.TIMEOUT,)
    assert _decision(card) == _decision(result)
    assert card.primary_source == "timeout"
