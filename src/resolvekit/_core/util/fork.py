"""Reset the locks and unfinished work that a forked child inherits."""

import os
import weakref
from typing import Protocol


class ForkReset(Protocol):
    """An object that another thread may be using when the process forks."""

    def _reset_after_fork(self) -> None:
        """Replace inherited locks and discard work left unfinished."""
        ...


_registered: weakref.WeakSet[ForkReset] = weakref.WeakSet()


def reset_in_forked_child(obj: ForkReset) -> None:
    """Call ``obj._reset_after_fork()`` in each forked child, while *obj* lives.

    Only the forking thread exists in the child, so a lock that another thread
    held is never released there.
    """
    _registered.add(obj)


def _reset_registered() -> None:
    for obj in list(_registered):
        obj._reset_after_fork()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_registered)
