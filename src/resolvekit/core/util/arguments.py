"""Errors for arguments that public functions no longer take."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps


def refuse_argument[**P, T](
    name: str, replacement: str
) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """Raise ``TypeError`` that names *replacement* when *name* is passed."""

    def decorate(function: Callable[P, T]) -> Callable[P, T]:
        @wraps(function)
        def checked(*args: P.args, **kwargs: P.kwargs) -> T:
            if name in kwargs:
                raise TypeError(f"there is no {name} argument; {replacement}")
            return function(*args, **kwargs)

        return checked

    return decorate
