"""Errors that name what to write instead of a removed argument."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps


def refuse_arguments[**P, T](
    **replacements: str,
) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """Raise ``TypeError`` with the replacement when a removed argument is passed.

    Args:
        **replacements: What to write instead, by the name of the argument.
    """

    def decorate(function: Callable[P, T]) -> Callable[P, T]:
        @wraps(function)
        def checked(*args: P.args, **kwargs: P.kwargs) -> T:
            for name in kwargs:
                if name in replacements:
                    raise TypeError(
                        f"there is no {name} argument; {replacements[name]}"
                    )
            return function(*args, **kwargs)

        return checked

    return decorate
