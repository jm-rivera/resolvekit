"""Shared fixtures for ``tests/core/``.

The ``empty_manifest`` autouse fixture isolates tests from the bundled
``_data/manifest.json`` so registry / download / resolver tests behave the
same whether or not the wheel manifest happens to be present in the
checkout. Remote integration tests keep the real manifest.
"""

from __future__ import annotations

from collections.abc import Generator

import pytest

from resolvekit._core.module_registry import _reset_manifest_cache


@pytest.fixture(autouse=True)
def empty_manifest(
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Generator[None, None, None]:
    """Isolate local tests while keeping the real registry for remote data tests.

    Tests that use the real manifest restore the iterators explicitly
    (see ``TestManifestDiscovery`` in ``test_module_registry``). Teardown
    clears the LRU cache so the next test parses afresh.
    """
    if request.node.get_closest_marker("requires_remote_data"):
        _reset_manifest_cache()
    else:
        monkeypatch.setattr(
            "resolvekit._core.module_registry._iter_manifest_modules",
            lambda: iter(()),
        )
        monkeypatch.setattr(
            "resolvekit._core.module_registry.iter_manifest_entries",
            lambda: iter(()),
        )
    yield
    _reset_manifest_cache()
