"""Errors that name what to write instead of a removed argument."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from inspect import signature

# What to write instead of each removed argument of bulk().
REMOVED_BULK_ARGUMENTS = {
    "output": (
        "use bulk(...).unnest() for the columns, and bulk(...).to() for the values"
    ),
    "not_found": (
        "use fill_value for a text such as 'UNKNOWN', and on_no_match for a policy "
        "such as 'raise'"
    ),
    "on_missing": "use on_no_value",
    "crosswalk": (
        "open the resolver with capabilities=[Corrections(...)], "
        "from resolvekit.capabilities"
    ),
}

# The code systems that entity() read under another name.
_ENTITY_ALIASES = {"alpha_2": "iso2", "alpha_3": "iso3", "numeric": "iso_numeric"}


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


def refuse_code_arguments[**P, T](function: Callable[P, T]) -> Callable[P, T]:
    """Raise ``TypeError`` with the ``from_system=`` call for a code system's name.

    Any code system can be in the loaded data, so each name that *function* does not
    take is refused in this way.
    """
    names = signature(function).parameters
    options = " and ".join(
        name for name, one in names.items() if one.kind is one.KEYWORD_ONLY
    )

    @wraps(function)
    def checked(*args: P.args, **kwargs: P.kwargs) -> T:
        for name in kwargs:
            if name not in names:
                system = _ENTITY_ALIASES.get(name, name)
                raise TypeError(
                    f"there is no {name} argument, only {options}; if {name} is a "
                    f'code system, write entity(..., from_system="{system}")'
                )
        return function(*args, **kwargs)

    return checked
