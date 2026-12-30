"""Base order does not matter to a verified overlay, and parent order does."""

from __future__ import annotations

import pytest

from resolvekit._core.datapack import DataPackLoader
from resolvekit._core.errors import MissingModuleDependencyError, OverlayConstraintError
from resolvekit._core.overlay_loader import OverlayLoader

from .test_verified_overlay import _overlay, _write_pack


@pytest.fixture
def packs(tmp_path):
    a = _write_pack(tmp_path / "a", "geo.a", {"geo/FRA": "France"})
    b = _write_pack(tmp_path / "b", "geo.b", {"geo/DEU": "Germany"})
    c = _write_pack(tmp_path / "c", "geo.c", {"geo/ITA": "Italy"})
    return a, b, c


def _load(overlay, bases, prior=()):
    loader = DataPackLoader()
    loaded = [loader.load(path) for path in bases]
    return OverlayLoader().load(
        overlay,
        base_modules={pack.module_id: pack for pack in loaded},
        prior_overlays=[loader.load(path) for path in prior],
    )


def test_same_bases_load_in_any_order(tmp_path, packs):
    a, b, _ = packs
    overlay = _overlay(tmp_path / "o", {}, bases=(a, b))
    _load(overlay, (a, b))
    _load(overlay, (b, a))


def test_different_base_set_is_rejected(tmp_path, packs):
    a, b, c = packs
    overlay = _overlay(tmp_path / "o", {}, bases=(a, b))
    with pytest.raises(OverlayConstraintError, match="recorded base modules"):
        _load(overlay, (a, b, c))
    with pytest.raises(MissingModuleDependencyError):
        _load(overlay, (a, c))


def test_parent_order_is_still_checked(tmp_path, packs):
    a, _, _ = packs
    p1 = _overlay(tmp_path / "p1", {}, bases=(a,))
    p2 = _overlay(tmp_path / "p2", {}, bases=(a,))
    child = _overlay(tmp_path / "child", {}, bases=(a,), parents=(p1, p2))
    _load(child, (a,), prior=(p1, p2))
    with pytest.raises(OverlayConstraintError, match="parent"):
        _load(child, (a,), prior=(p2, p1))
