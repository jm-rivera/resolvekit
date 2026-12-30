"""The arguments that take one of a few words, and their check."""

from __future__ import annotations

import difflib
from typing import Literal, get_args

# What bulk() does with a row that has no value, for each cause.
OnNoMatch = Literal["warn", "null", "raise"]
OnAmbiguous = Literal["warn", "null", "raise", "best"]
# The policy of resolve_id(), which returns one value.
IdOnAmbiguous = Literal["raise", "null", "best"]
OnNoValue = Literal["warn", "null", "raise"]
OnError = Literal["raise", "warn", "null", "keep"]
# The policy of a view, which also answers for one value.
ViewOnNoValue = Literal["auto", "null", "raise"]
# When suggest() looks for misspelt names.
SuggestFuzzy = Literal["auto", "always", "never"]


def check_policy(name: str, value: object, policy: object) -> None:
    """Raise ``ValueError`` when *value* is not one of the choices of an argument.

    Args:
        name: Name of the argument.
        value: What the caller passed.
        policy: The ``Literal`` type that lists the choices.
    """
    choices = get_args(policy)
    if value in choices:
        return
    matches = (
        difflib.get_close_matches(value, choices, n=1, cutoff=0.6)
        if isinstance(value, str)
        else []
    )
    hint = f"; did you mean {matches[0]!r}?" if matches else ""
    raise ValueError(
        f"{name}={value!r} is not valid; "
        f"expected one of {', '.join(map(repr, choices))}{hint}"
    )


def check_row_policies(
    *, on_no_match: str, on_ambiguous: str, on_no_value: str, on_error: str
) -> None:
    """Check the policies of a call before its first row."""
    check_policy("on_error", on_error, OnError)
    check_policy("on_ambiguous", on_ambiguous, OnAmbiguous)
    check_policy("on_no_match", on_no_match, OnNoMatch)
    check_policy("on_no_value", on_no_value, OnNoValue)
