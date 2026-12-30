"""Tests for the packed tables of strings."""

from resolvekit._core.util.string_table import StringTable


def test_find_returns_every_place_of_a_string() -> None:
    """The strings differ in width, repeat and outnumber one batch."""
    strings = ["", "a", "\u00e9", "\u4e2d", "\U0001f1e9", "\ud800", "a"]
    strings += [f"name {i % 1200}" for i in range(1993)]
    strings += [f"later {i % 3000}" for i in range(5000)]
    places: dict[str, list[int]] = {}
    for place, string in enumerate(strings):
        places.setdefault(string, []).append(place)

    # The last strings are not among the first.
    table = StringTable(iter(strings[:2000]))
    table.extend(iter(strings[2000:]))

    assert list(table) == strings
    assert [table[i] for i in range(len(table))] == strings
    assert {string: table.find(string) for string in places} == places
    assert not any(f"{string}\ud801" in table for string in places)
    assert StringTable([]).find("a") == []
