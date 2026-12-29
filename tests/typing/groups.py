"""Static assertions exercised by the project's ty check."""

from typing import assert_type

import resolvekit as rk
from resolvekit import Resolver


def check_membership(resolver: Resolver, names: list[str]) -> None:
    group = resolver.group("EU")
    assert_type(group.contains("France"), bool)
    assert_type(group.contains(250, from_system="iso_numeric"), bool)
    assert_type(group.contains(names), list[bool])

    source = "World Bank income groups"
    assert_type(resolver.group_of("France", source=source), str | None)
    assert_type(rk.group_of("France", source=source), str | None)
    assert_type(rk.group_of(names, source=source), list[str | None])
