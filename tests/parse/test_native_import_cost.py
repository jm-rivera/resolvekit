"""Native bulk inputs do not require optional dataframe dependencies."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest


@pytest.mark.parametrize("kind", ["list", "tuple", "dict"])
@pytest.mark.parametrize("operation", ["bulk", "bulk_context", "parse_bulk"])
def test_native_calls_do_not_import_optional_dependencies(
    parse_geo_datapack: Path, kind: str, operation: str
) -> None:
    if operation == "parse_bulk" and importlib.util.find_spec("ahocorasick_rs") is None:
        pytest.skip("requires parsing extra")
    script = """
import sys
from resolvekit import Resolver

resolver = Resolver.from_datapacks(datapack_paths=[sys.argv[1]], warm=False)
kind, operation = sys.argv[2:]
values = {'United States': 'Kenya'} if kind == 'dict' else (
    ['United States'] if kind == 'list' else ('United States',)
)
if operation == 'parse_bulk':
    result = resolver.parse_bulk(values=values)
    assert [(entity.row_idx, entity.surface) for entity in result.entities] == [(0, 'United States')]
else:
    kwargs = {'context': {'country': 'US'}} if operation == 'bulk_context' else {}
    result = resolver.bulk(values=values, to='iso3', **kwargs)
    # Kenya is outside the United States.
    expected = 'USA' if kind != 'dict' else None if kwargs else 'KEN'
    assert result == ({'United States': expected} if kind == 'dict' else
                      [expected] if kind == 'list' else (expected,))
assert not {'pandas', 'polars', 'numpy'} & sys.modules.keys()
"""
    subprocess.run(
        [sys.executable, "-c", script, str(parse_geo_datapack), kind, operation],
        check=True,
        capture_output=True,
        text=True,
    )


def test_custom_metaclass_does_not_spoof_builtin_classification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins

    from resolvekit.core.api.bulk.native import _detect_input_kind, _is_per_row_value

    class SpoofingMeta(type):
        __hash__ = None

        def __eq__(cls, other: object) -> bool:
            return True

    class Unsupported(metaclass=SpoofingMeta):
        pass

    value = Unsupported()
    with pytest.raises(TypeError, match="got 'Unsupported'"):
        _detect_input_kind(value)
    imported: list[str] = []
    original_import = builtins.__import__

    def record_import(name: str, *args: Any, **kwargs: Any) -> object:
        imported.append(name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", record_import)
    assert _is_per_row_value(value) is False
    assert "pandas" in imported
