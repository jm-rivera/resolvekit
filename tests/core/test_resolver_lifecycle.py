"""Tests for Resolver lifecycle: close(), context manager, resolve-after-close."""

import pickle

import pytest

from resolvekit._core.api import Resolver
from resolvekit._core.engine.decision import ThresholdDecisionPolicy
from resolvekit._core.explain import NullTraceSink
from resolvekit._core.model import ResolutionStatus
from resolvekit._core.util.normalization import TextNormalizer
from resolvekit.errors import ResolverClosedError
from tests.conftest import MockEntityStore, single_pack_runner


def _make_resolver() -> Resolver:
    """Create a minimal resolver for lifecycle tests."""
    store = MockEntityStore(codes={("iso2", "us"): ["country/USA"]})
    runner = single_pack_runner(
        trace_sink=NullTraceSink(),
        store=store,
        sources=[],
        decision_policy=ThresholdDecisionPolicy(
            score_threshold=0.8, min_gap=0.1, gap_inclusive=True
        ),
    )
    return Resolver(runner=runner, normalizer=TextNormalizer())


class TestResolverClose:
    def test_close_is_idempotent(self):
        resolver = _make_resolver()
        resolver.close()
        resolver.close()  # should not raise

    def test_resolve_after_close_raises(self):
        resolver = _make_resolver()
        resolver.close()

        with pytest.raises(ResolverClosedError):
            resolver.resolve("US")

    def test_explain_after_close_raises(self):
        resolver = _make_resolver()
        result = resolver.resolve("US")
        resolver.close()

        with pytest.raises(ResolverClosedError):
            result.explain()

    def test_context_manager_closes(self):
        with _make_resolver() as resolver:
            assert not resolver._closed

        assert resolver._closed

    def test_context_manager_closes_on_exception(self):
        with (
            pytest.raises(ValueError, match="test error"),
            _make_resolver() as resolver,
        ):
            raise ValueError("test error")

        assert resolver._closed

    def test_context_manager_resolve_works(self, geo_test_datapack):
        with Resolver.from_datapacks(datapack_paths=[geo_test_datapack]) as resolver:
            result = resolver.resolve("US")
            assert result.status == ResolutionStatus.RESOLVED

    def test_resolve_after_context_manager_raises(self, geo_test_datapack):
        with Resolver.from_datapacks(datapack_paths=[geo_test_datapack]) as resolver:
            pass

        with pytest.raises(ResolverClosedError):
            resolver.resolve("US")


def test_pickling_a_resolver_says_what_to_do():
    with (
        Resolver.from_records([{"name": "A"}], name="name", cache=False) as resolver,
        pytest.raises(TypeError, match="from_bundle"),
    ):
        pickle.dumps(resolver)
