"""Tests for the Resolver ``default_timeout`` argument."""

from __future__ import annotations

import math
from functools import partial
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from resolvekit.core.api.resolver import Resolver

_COUNTRIES = Path(__file__).parents[1] / "src/resolvekit/_data/geo/countries"


def _make_resolver(
    default_timeout: float | None = None, cache_size: int = 0
) -> Resolver:
    runner = MagicMock()
    runner.available_packs = frozenset({"geo"})
    return Resolver(
        runner=runner, cache_size=cache_size, default_timeout=default_timeout
    )


def test_resolver_default_timeout_stored() -> None:
    r = _make_resolver(default_timeout=5.0)
    assert r._default_timeout == 5.0


def test_resolver_default_timeout_none_by_default() -> None:
    r = _make_resolver()
    assert r._default_timeout is None


@pytest.mark.parametrize("value", [math.inf, math.nan, 0.0, -1.0, True, "5"])
@pytest.mark.parametrize(
    "build",
    [
        _make_resolver,
        partial(Resolver.auto, warm=False),
        partial(Resolver.lite, warm=False),
        partial(Resolver.from_modules, module_ids=["geo.countries"], warm=False),
        partial(Resolver.from_datapacks, datapack_paths=[_COUNTRIES], warm=False),
        partial(
            Resolver.from_records, [{"name": "Amber Field"}], name="name", warm=False
        ),
    ],
    ids=["init", "auto", "lite", "modules", "datapacks", "records"],
)
def test_unusable_default_timeout_is_rejected_when_built(build, value) -> None:
    with pytest.raises(
        ValueError, match="default_timeout must be a positive finite number"
    ):
        build(default_timeout=value)


def test_unusable_default_timeout_is_rejected_by_a_spec() -> None:
    with pytest.raises(ValueError, match="default_timeout"):
        Resolver.from_spec({"source": "auto", "default_timeout": math.inf})


def test_numpy_default_timeout_is_stored_as_a_float() -> None:
    value = pytest.importorskip("numpy").float32(5)
    assert type(_make_resolver(default_timeout=value)._default_timeout) is float


def test_resolver_resolve_uses_default_timeout() -> None:
    r = _make_resolver(default_timeout=2.0)
    calls: list[float | None] = []

    def spy(
        text,
        *,
        normalized_domain,
        context,
        include_entity,
        timeout,
        _self_ref=None,
        deadline=None,
    ):
        calls.append(timeout)
        from resolvekit.core.model.result import (
            ReasonCode,
            ResolutionResult,
            ResolutionStatus,
        )

        return ResolutionResult(
            status=ResolutionStatus.NO_MATCH, reasons=[ReasonCode.INVALID_QUERY]
        )

    r._resolve_inner = spy  # type: ignore[method-assign]
    r.resolve("US")
    assert calls == [2.0]


def test_resolver_resolve_per_call_timeout_overrides_default() -> None:
    r = _make_resolver(default_timeout=10.0)
    calls: list[float | None] = []

    def spy(
        text,
        *,
        normalized_domain,
        context,
        include_entity,
        timeout,
        _self_ref=None,
        deadline=None,
    ):
        calls.append(timeout)
        from resolvekit.core.model.result import (
            ReasonCode,
            ResolutionResult,
            ResolutionStatus,
        )

        return ResolutionResult(
            status=ResolutionStatus.NO_MATCH, reasons=[ReasonCode.INVALID_QUERY]
        )

    r._resolve_inner = spy  # type: ignore[method-assign]
    r.resolve("US", timeout=1.0)
    assert calls == [1.0]


def test_resolver_resolve_negative_timeout_raises() -> None:
    r = _make_resolver()
    with pytest.raises(ValueError, match="timeout must be a positive finite number"):
        r.resolve("US", timeout=-1.0)


def test_resolver_from_modules_kwargs_only() -> None:
    with pytest.raises(TypeError):
        Resolver.from_modules(["geo"])  # type: ignore[call-arg]


def test_resolver_from_modules_kwargs_accepted() -> None:
    # Only the signature is checked, since loading modules can fail
    import inspect

    sig = inspect.signature(Resolver.from_modules)
    list(sig.parameters)
    non_cls = [p for p in sig.parameters.values() if p.name != "cls"]
    for p in non_cls:
        assert p.kind in (
            inspect.Parameter.KEYWORD_ONLY,
            inspect.Parameter.VAR_KEYWORD,
        ), f"Parameter {p.name!r} is not keyword-only: {p.kind}"


def test_resolver_from_datapacks_kwargs_only() -> None:
    with pytest.raises(TypeError):
        Resolver.from_datapacks(["/tmp/fake"])  # type: ignore[call-arg]


def test_resolver_auto_kwargs_only() -> None:
    with pytest.raises(TypeError):
        Resolver.auto(["geo"])  # type: ignore[call-arg]


def test_resolver_from_modules_accepts_domains_kwarg() -> None:
    import inspect

    sig = inspect.signature(Resolver.from_modules)
    assert "domains" in sig.parameters
    assert "packs" not in sig.parameters


def test_resolver_from_datapacks_accepts_domains_kwarg() -> None:
    import inspect

    sig = inspect.signature(Resolver.from_datapacks)
    assert "domains" in sig.parameters
    assert "packs" not in sig.parameters
