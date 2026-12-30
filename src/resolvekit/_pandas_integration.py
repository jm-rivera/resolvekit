"""Registers the ``resolvekit`` accessor of ``pd.Series``."""

from __future__ import annotations

import threading

_lock = threading.Lock()


def register() -> None:
    """Register the ``resolvekit`` pandas Series accessor (idempotent)."""
    try:
        import pandas as pd
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "The pandas integration requires pandas. "
            "Install it with: pip install 'resolvekit[pandas]'"
        ) from exc

    from resolvekit._series_accessor import SeriesAccessor

    with _lock:
        if "resolvekit" not in vars(pd.Series):
            pd.api.extensions.register_series_accessor("resolvekit")(SeriesAccessor)
