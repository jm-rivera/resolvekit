"""Registers the ``resolvekit`` accessors of pandas Series and DataFrames."""

from __future__ import annotations

import threading
from typing import Any, override

_lock = threading.Lock()


def register() -> None:
    """Register the ``resolvekit`` pandas accessors (idempotent)."""
    try:
        import pandas as pd
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "The pandas integration requires pandas. "
            "Install it with: pip install 'resolvekit[pandas]'"
        ) from exc

    from resolvekit._accessors import FrameAccessor, SeriesAccessor

    class PandasFrameAccessor(FrameAccessor):
        @override
        def _label(self, name: Any) -> Any:
            columns = self._frame.columns
            if not isinstance(columns, pd.MultiIndex):
                return name
            parts = name if isinstance(name, tuple) else (name,)
            label = parts + ("",) * (columns.nlevels - len(parts))
            if label not in columns and name in columns:
                raise ValueError(
                    f"{name!r} stands for a group of columns in the frame; name one "
                    f"column in a mapping, such as {label!r}"
                )
            return label

        @override
        def _with_columns(self, columns: dict[str, Any]) -> pd.DataFrame:
            # assign() takes only text as names, and a pandas label can be anything.
            # Without names it copies the frame as each version of pandas needs.
            frame = self._frame.assign()
            for name, values in columns.items():
                frame[name] = values
            return frame

    with _lock:
        if "resolvekit" not in vars(pd.Series):
            pd.api.extensions.register_series_accessor("resolvekit")(SeriesAccessor)
        if "resolvekit" not in vars(pd.DataFrame):
            pd.api.extensions.register_dataframe_accessor("resolvekit")(
                PandasFrameAccessor
            )
