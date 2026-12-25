"""The comparison of the lists kept by hand with Wikidata and the WTO's file."""

from __future__ import annotations

import json
from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest

from resolvekit.builder.group_snapshots import (
    GroupSnapshot,
    ListSnapshot,
    MemberSnapshot,
    load_lists,
)
from scripts.data_maintenance.refresh_groups.hand_kept import (
    KNOWN_DIFFERENCES,
    WIKIDATA_ITEMS,
    WTO_FILE,
    compare_hand_kept,
    describe,
)
from scripts.data_maintenance.refresh_groups.packs import read_packs

TODAY = date(2026, 12, 24)

# Rows as the services send them: property, organization, member, ISO3, end, rank.
OPEC, MERCOSUR, NATO = "Q7795", "Q4264", "Q7184"
ROWS = [
    ("P463", OPEC, "Q262", "DZA", None, "NormalRank"),
    ("P463", OPEC, "Q916", "AGO", "2024-01-01T00:00:00Z", "NormalRank"),
    ("P463", OPEC, "Q736", "ECU", None, "DeprecatedRank"),
    ("P527", OPEC, "Q1000", "GAB", None, "NormalRank"),
    ("P463", MERCOSUR, "Q414", "ARG", None, "NormalRank"),
    ("P463", MERCOSUR, "Q717", "VEN", None, "NormalRank"),
    ("P463", NATO, "Q55", None, None, "NormalRank"),
    ("P463", NATO, "Q756617", None, None, "NormalRank"),
    ("P463", NATO, "Q458", None, None, "NormalRank"),
]
WTO = b"""
{ code:"AFG", joindate:"2016.07.29", name:"Afghanistan", mbrstatus: "MBR" },
{ code:"CHT", joindate:"2002.01.01", name:"Chinese Taipei", mbrstatus: "MBR" },
{ code:"DZA", joindate:"", name:"Algeria", mbrstatus: "OBS" },
{ code:"EEC", joindate:"1995.01.01", name:"European Union", mbrstatus: "MBR" },
"""


@pytest.fixture(scope="module")
def packs():
    return read_packs()


def fetch(url):
    if url == WTO_FILE:
        return WTO
    query = parse_qs(urlsplit(url).query)["query"][0]
    entity = "http://www.wikidata.org/entity/"
    bindings = []
    for prop, group, member, iso3, end, rank in ROWS:
        if f"ps:{prop}" not in query or f"wd:{group}" not in query:
            continue
        row = {
            "group": entity + group,
            "member": entity + member,
            "rank": f"http://wikiba.se/ontology#{rank}",
            "iso3": iso3,
            "end": end,
        }
        bindings.append({k: {"value": v} for k, v in row.items() if v})
    return json.dumps({"results": {"bindings": bindings}}).encode()


def snapshot(list_id, *members):
    return ListSnapshot(
        id=list_id,
        publisher="Test",
        name="Members",
        edition="2026",
        published=date(2026, 1, 1),
        read=TODAY,
        url="https://example.org",
        licence="CC0 1.0",
        reuse="open",
        check_after=date(2027, 1, 1),
        groups=[
            GroupSnapshot(
                id=f"groups/{list_id}",
                name=list_id,
                members=[MemberSnapshot.model_validate(member) for member in members],
            )
        ],
    )


def iso3(*codes):
    return [{"iso3": code} for code in codes]


@pytest.mark.parametrize(
    "ours",
    [
        # Angola left, Ecuador's statement is deprecated, Gabon is under P527 only.
        snapshot("OPEC", *iso3("DZA", "GAB")),
        snapshot("OPEC", {"iso3": "AGO", "until": "2024-01-01"}, *iso3("DZA", "GAB")),
        # Wikidata still lists Venezuela.
        snapshot("MERCOSUR", *iso3("ARG")),
        # Two countries whose items have no ISO3 code, and a bloc.
        snapshot("NATO", {"entity": "EuropeanUnion"}, *iso3("DNK", "NLD")),
        snapshot("WTO", {"entity": "EuropeanUnion"}, *iso3("AFG", "TWN")),
    ],
)
def test_lists_that_agree_are_not_reported(ours, packs):
    result = compare_hand_kept([ours], fetch, today=TODAY)

    assert result.agree == [ours.id]
    assert not result.needs_a_person
    assert "1 lists agree" in "\n".join(describe(result, packs))


def test_a_known_difference_that_is_gone_is_reported(packs):
    """Venezuela is a member on both sides, so the entry in the table is stale."""
    ours = snapshot("MERCOSUR", *iso3("ARG", "VEN"))
    result = compare_hand_kept([ours], fetch, today=TODAY)

    assert result.settled == {"MERCOSUR": ("VEN",)}
    assert result.needs_a_person
    assert "Venezuela" in "\n".join(describe(result, packs))


def test_lists_without_another_source_are_named(packs):
    lists = [snapshot("CPTPP", *iso3("ARG")), snapshot("BRIC", *iso3("ARG"))]
    fixed = lists[1].model_copy(update={"fixed": True})
    result = compare_hand_kept([lists[0], fixed], fetch, today=TODAY)

    assert result.no_source == ["CPTPP"]
    assert not result.needs_a_person
    assert "CPTPP" in "\n".join(describe(result, packs))


def test_differences_name_both_sides(packs):
    result = compare_hand_kept(
        [
            snapshot("OPEC", *iso3("DZA", "AGO")),
            snapshot("WTO", *iso3("AFG", "TWN", "DZA")),
        ],
        fetch,
        today=TODAY,
    )

    opec, wto = result.differences["OPEC"], result.differences["WTO"]
    assert (opec.only_ours, opec.only_theirs) == (("AGO",), ("GAB",))
    assert (wto.only_ours, wto.only_theirs) == (("DZA",), ("EuropeanUnion",))
    text = "\n".join(describe(result, packs))
    assert "Angola" in text
    assert "European Union" in text


def test_text_from_a_source_cannot_become_markdown(packs, monkeypatch):
    """Anyone can edit Wikidata, and GitHub acts on mentions and keywords."""
    hostile = "@octocat closes #125 ![x](https://evil.example/p.png)"
    monkeypatch.setattr(
        f"{__name__}.ROWS",
        [*ROWS, ("P463", OPEC, "Q1", hostile, None, "NormalRank")],
    )

    def fetch_or_fail(url):
        if url == WTO_FILE:
            return WTO.replace(b"AFG", hostile.encode())
        return fetch(url)

    lists = [snapshot("OPEC", *iso3("DZA")), snapshot("WTO", *iso3("TWN"))]
    result = compare_hand_kept(lists, fetch_or_fail, today=TODAY)
    assert result.differences["OPEC"].only_theirs == ("GAB",)
    assert f"`{hostile}`" in "\n".join(describe(result, packs))

    def failing(url):
        raise ValueError(hostile)

    result = compare_hand_kept(lists, failing, today=TODAY)
    lines = [line for line in describe(result, packs) if hostile in line]
    assert lines
    assert all(line.endswith(f"{hostile}`") for line in lines)


def test_a_source_that_fails_does_not_stop_the_other(packs):
    def broken(url):
        if url == WTO_FILE:
            return b"<html>moved</html>"
        return fetch(url)

    result = compare_hand_kept(
        [snapshot("WTO", *iso3("AFG")), snapshot("OPEC", *iso3("DZA", "GAB"))],
        broken,
        today=TODAY,
    )

    assert set(result.failures) == {"WTO"}
    assert not result.differences
    assert describe(result, packs)


def test_an_organization_without_members_in_wikidata_is_a_failure():
    result = compare_hand_kept([snapshot("GCC", *iso3("BHR"))], fetch, today=TODAY)

    assert set(result.failures) == {"GCC"}
    assert not result.differences


def test_the_compared_lists_are_in_the_catalogue():
    lists = {one.id: one for one in load_lists()}

    assert WIKIDATA_ITEMS.keys() <= lists.keys()
    assert KNOWN_DIFFERENCES.keys() <= WIKIDATA_ITEMS.keys()
    for list_id, item in WIKIDATA_ITEMS.items():
        assert len(lists[list_id].groups) == 1
        if "wikidata.org" in lists[list_id].url:
            assert lists[list_id].url.endswith(f"/{item}")
