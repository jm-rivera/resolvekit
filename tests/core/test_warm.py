"""Tests for building the name index before the first call."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch

import pytest

from resolvekit import Resolver
from resolvekit._core.engine import MultiPackRunner


@pytest.fixture
def warmed(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """An event that is set once a resolver has built its index."""
    done = threading.Event()
    warm = MultiPackRunner.warm

    def observed(self: MultiPackRunner) -> None:
        warm(self)
        done.set()

    monkeypatch.setattr(MultiPackRunner, "warm", observed)
    return done


def _open(*, warm: bool) -> Resolver:
    return Resolver.from_records(
        [{"name": "Amber Works"}], name="name", cache=False, warm=warm
    )


def test_a_resolver_warms_in_the_background(warmed: threading.Event) -> None:
    with _open(warm=True):
        assert warmed.wait(timeout=10)


def test_warm_false_waits_for_the_call(warmed: threading.Event) -> None:
    with _open(warm=False) as resolver:
        assert not warmed.is_set()
        resolver.warm()
        assert warmed.is_set()
        assert resolver.resolve_id("Amber Works")


class TestModuleLevelWarm:
    def test_warm_calls_resolver_warm(self) -> None:
        import resolvekit
        import resolvekit._convenience as conv

        stub_resolver = MagicMock()
        stub_resolver.warm = MagicMock()

        with patch.object(conv, "_get_default", return_value=stub_resolver):
            resolvekit.warm()

        stub_resolver.warm.assert_called_once()
