"""Give the matchers of a saved selection their functions back."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence

from resolvekit.capabilities._declarations import (
    Capability,
    ForDomain,
    Matcher,
    SavedMatcher,
)

_COMPARED = ("evidence", "accept_from", "batch_size", "version")


class MatcherBindingError(ValueError):
    """The ``matchers=`` differ from those that a recipe or bundle declares."""


def matchers_by_name(matchers: Sequence[Matcher]) -> dict[str, Matcher]:
    """Index the caller's matchers.

    Raises:
        TypeError: If *matchers* is not a sequence of ``Matcher`` objects.
        MatcherBindingError: If two of them have one name.
    """
    if not isinstance(matchers, Sequence):
        raise TypeError("matchers must be a sequence of Matcher objects")
    named: dict[str, Matcher] = {}
    for index, matcher in enumerate(matchers):
        if type(matcher) is not Matcher:
            raise TypeError(f"matchers[{index}] must be a Matcher, got {matcher!r}")
        if matcher.name in named:
            raise MatcherBindingError(f"Duplicate matcher {matcher.name!r} in matchers")
        named[matcher.name] = matcher
    return named


def restore_matchers(
    selection: Sequence[Capability] | None, supplied: Mapping[str, Matcher]
) -> tuple[Capability, ...] | None:
    """Replace each saved matcher with the supplied one of the same name.

    Raises:
        MatcherBindingError: If a matcher is missing, is not part of the
            selection, or differs from the saved one in a field.
    """
    saved = list(_saved_matchers(selection or ()))
    names = dict.fromkeys(matcher.name for matcher in saved)
    if missing := [name for name in names if name not in supplied]:
        raise MatcherBindingError(
            f"The saved selection uses matchers that were not supplied: {_quoted(missing)}"
        )
    if extra := [name for name in supplied if name not in names]:
        raise MatcherBindingError(
            f"The saved selection has no matchers with these names: {_quoted(extra)}"
        )
    for declared in saved:
        matcher = supplied[declared.name]
        differences = [
            f"{field} is {getattr(matcher, field)!r}, saved as "
            f"{getattr(declared, field)!r}"
            for field in _COMPARED
            if getattr(matcher, field) != getattr(declared, field)
        ]
        if differences:
            raise MatcherBindingError(
                f"Matcher {declared.name!r} differs from the saved one: "
                f"{'; '.join(differences)}"
            )
    return None if selection is None else _restored(selection, supplied)


def _saved_matchers(selection: Sequence[Capability]) -> Iterator[SavedMatcher]:
    for declaration in selection:
        if isinstance(declaration, SavedMatcher):
            yield declaration
        elif isinstance(declaration, ForDomain):
            yield from _saved_matchers(declaration.capabilities)


def _restored(
    selection: Sequence[Capability], supplied: Mapping[str, Matcher]
) -> tuple[Capability, ...]:
    def restore(declaration: Capability) -> Capability:
        if isinstance(declaration, SavedMatcher):
            return supplied[declaration.name]
        if isinstance(declaration, ForDomain):
            scoped = _restored(declaration.capabilities, supplied)
            return ForDomain(declaration.domain, scoped)
        return declaration

    return tuple(map(restore, selection))


def _quoted(names: Sequence[str]) -> str:
    return ", ".join(map(repr, names))
