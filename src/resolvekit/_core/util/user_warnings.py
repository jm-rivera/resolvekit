"""Warnings that point at the code of the user."""

from __future__ import annotations

import contextlib
import warnings
from pathlib import Path

from resolvekit._core.errors_base import ResolvekitWarning

# The open() method of a capability runs inside contextlib. A prefix has to be shorter
# than the path that it matches.
_SKIPPED = (
    str(Path(__file__).parents[2]),
    str(Path(contextlib.__file__).with_suffix("")),
)


def warn_user(message: str) -> None:
    """Warn at the first caller outside the package."""
    warnings.warn(message, ResolvekitWarning, skip_file_prefixes=_SKIPPED)
