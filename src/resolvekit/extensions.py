"""Raise an error that names the public modules."""

from resolvekit._lazy import PUBLIC_MODULES

raise ImportError(f"{__name__} is removed; use {PUBLIC_MODULES}")
