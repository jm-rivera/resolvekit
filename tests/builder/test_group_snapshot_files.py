"""Group snapshots: the files, the rules, and the compiled catalogue."""

from __future__ import annotations

import json
import re
from datetime import date

import pytest
from pydantic import ValidationError

import resolvekit as rk
from resolvekit.builder import group_snapshots
from resolvekit.builder.group_snapshots import (
    CATALOGUE_PATH,
    PAGE_PATH,
    PUBLISHERS_FILE,
    SNAPSHOTS_DIR,
    GroupSnapshot,
    ListSnapshot,
    MemberSnapshot,
    PackIndex,
    PublisherSnapshot,
    catalogue_is_current,
    compile_lists,
    dump_list,
    load_list,
    load_lists,
    overdue_lists,
    write_list,
)
from resolvekit.builder.source_files import SourceFileError
from scripts.build import compile_groups
from scripts.data_maintenance.refresh_groups.update import next_snapshot

PACKS = PackIndex(
    entity_ids=frozenset({"country/COG", "country/FRA", "node/x", "region/1"}),
    iso3={"COG": "country/COG", "FRA": "country/FRA"},
)
PUBLISHERS = (PublisherSnapshot(name="OECD"), PublisherSnapshot(name="UN"))
FRANCE = {"iso3": "FRA"}


def _list(list_id="A", *groups, **fields):
    """A valid list. Each group is a dict that overrides a valid group."""
    defaults = {
        "id": list_id,
        "publisher": "OECD",
        "name": "Test list",
        "edition": "1",
        "published": "2020-01-01",
        "read": "2020-01-02",
        "check_after": "2021-01-01",
        "url": "https://example.org",
        "licence": "CC BY 4.0",
        "reuse": "open",
        "groups": [
            {"id": f"groups/{list_id}.{n}", "name": f"Group {n}", "members": [FRANCE]}
            | group
            for n, group in enumerate(groups or ({},))
        ],
    }
    return ListSnapshot.model_validate(defaults | fields)


def _compile(*lists, publishers=PUBLISHERS, matchable_names=None):
    return compile_lists(
        publishers, lists, packs=PACKS, matchable_names=matchable_names or {}
    )


def test_shipped_files_are_what_the_snapshots_compile_to(tmp_path):
    assert catalogue_is_current(), "run scripts.build.compile_groups"
    assert not catalogue_is_current(CATALOGUE_PATH.with_name("missing.json"))
    edited = tmp_path / PAGE_PATH.name
    edited.write_bytes(PAGE_PATH.read_bytes() + b"\n")
    assert not catalogue_is_current(page=edited)


def test_every_source_on_the_reference_page_opens_its_list():
    listed = []
    page = PAGE_PATH.read_text(encoding="utf-8")
    for source, name in re.findall(r'^\| `(".+?")` \| (.+?) \|', page, re.M):
        opened = rk.groups(source=json.loads(source))
        ((publisher, list_name),) = {(one.publisher, one.list_name) for one in opened}
        assert list_name == name, source
        (row,) = re.findall(rf"^\| `{re.escape(source)}` \|.*$", page, re.M)
        listed.append((publisher, name, row.split(" | ")[-2]))
    assert sorted(listed) == sorted(
        (one.publisher, one.name, one.reuse) for one in load_lists()
    )


@pytest.mark.parametrize(
    "path",
    sorted(p for p in SNAPSHOTS_DIR.glob("*.yaml") if p.name != PUBLISHERS_FILE),
    ids=lambda path: path.stem,
)
def test_writing_a_loaded_list_changes_no_byte(path, tmp_path):
    written = write_list(load_list(path), tmp_path)
    assert (written.name, written.read_bytes()) == (path.name, path.read_bytes())


def test_file_has_one_line_per_member_in_one_order(tmp_path):
    members = [
        {"code": "011", "label": "No, really: a #line"},
        {"entity": "region/1"},
        {"iso3": "FRA", "from": "2010-01-01"},
        {"iso3": "FRA", "from": "2000-01-01", "until": "2005-01-01"},
        {"iso3": "COG", "label": "Congo"},
    ]
    snapshot = _list("A", {"code": "002", "members": members})
    text = dump_list(snapshot)
    assert [line.strip() for line in text.splitlines() if "- {" in line] == [
        "- {iso3: COG, label: Congo}",
        "- {iso3: FRA, from: 2000-01-01, until: 2005-01-01}",
        "- {iso3: FRA, from: 2010-01-01}",
        "- {entity: region/1}",
        "- {code: '011', label: 'No, really: a #line'}",
    ]
    reversed_members = _list("A", {"code": "002", "members": members[::-1]})
    assert dump_list(reversed_members) == text
    assert _compile(reversed_members) == _compile(snapshot)
    members[3]["scheduled"] = True
    scheduled = _list("A", {"code": "002", "members": members})
    assert "until: 2005-01-01, scheduled: true}" in dump_list(scheduled)
    assert _compile(scheduled) == _compile(snapshot)

    loaded = load_list(write_list(snapshot, tmp_path))
    assert dump_list(loaded) == text
    # The # in the label above is no comment.
    # A copied file would give the same list twice.
    (tmp_path / "B.yaml").write_text(text)
    with pytest.raises(SourceFileError):
        load_list(tmp_path / "B.yaml")


def test_compiled_group_has_ids_dates_and_names_of_matchable_records():
    snapshot = _list(
        "A",
        {
            "names": ["The Group"],
            "shared_names": ["Asia"],
            "entities": ["node/x"],
            "defines": "region/1",
            "members": [
                FRANCE,
                {"iso3": "COG", "label": "Congo", "until": "2001-01-01"},
                {"code": "IND", "label": "Indus Basin"},
            ],
        },
    )
    snapshot = snapshot.model_copy(
        update={"code_system": "oecd:dotstat", "via": "UN", "edition": None}
    )
    names = {"groups/A.0": ("GROUP 0", "G0", "ASIA"), "node/x": ("X",)}
    compiled = json.loads(_compile(snapshot, matchable_names=names))
    assert compiled["lists"][0]["history_from"] == "2020-01-01"
    assert compiled["lists"][0]["code_system"] == "oecd:dotstat"
    assert compiled["lists"][0]["via"] == "UN"
    assert "edition" not in compiled["lists"][0]
    assert compiled["lists"][0]["groups"] == [
        {
            "id": "groups/A.0",
            "name": "Group 0",
            "names": ["The Group", "G0", "X"],
            "shared_names": ["Asia"],
            "defines": "region/1",
            "entities": ["node/x"],
            "members": "0 1 2",
        }
    ]
    assert compiled["names"] == dict.fromkeys(
        ["group 0", "the group", "g0", "x", "asia"], "0"
    )
    assert compiled["members"] == [
        "country/COG||2001-01-01|Congo",
        "country/FRA",
        "|||Indus Basin|IND",
    ]


@pytest.mark.parametrize(
    "fields",
    [
        {"url": None},
        {"edition": ""},
        {"via": ""},
        {"licence": None},
        {"reuse": None},
        {"reuse": "free"},
        {"published": None},
        {"check_after": None},
        {"surprise": 1},
    ],
)
def test_list_needs_its_source_and_dates(fields):
    with pytest.raises(ValidationError):
        _list(**fields)


@pytest.mark.parametrize(
    "member",
    [
        {},
        {"code": "IND"},
        {"iso3": "FRA", "entity": "region/1"},
        {"iso3": "FRA", "from": "2001-01-01", "until": "2001-01-01"},
        {"iso3": "FRA", "since": "2001-01-01"},
        # The compiled file joins the fields of a member with this character.
        {"iso3": "FRA", "label": "France | Monaco"},
        {"code": "FR|MC", "label": "France and Monaco"},
    ],
)
def test_member_is_one_thing_for_one_period(member):
    with pytest.raises(ValidationError):
        MemberSnapshot.model_validate(member)


def _periods(*periods):
    return {
        "members": [
            FRANCE | dict(zip(("from", "until"), period, strict=False))
            for period in periods
        ]
    }


@pytest.mark.parametrize(
    "lists",
    [
        pytest.param([_list("A", {"members": [{"iso3": "ZZZ"}]})], id="iso3"),
        pytest.param([_list("A", {"members": [{"entity": "no"}]})], id="entity"),
        pytest.param([_list("A", {"defines": "no"})], id="defines"),
        pytest.param([_list("A", {"entities": ["no"]})], id="entities"),
        pytest.param([_list("A", {"members": []})], id="empty"),
        pytest.param([_list("A", {"members": [FRANCE, FRANCE]})], id="duplicate"),
        pytest.param(
            [_list("A", _periods(("2000-01-01", "2010-01-01"), ("2009-12-31",)))],
            id="overlap",
        ),
        pytest.param([_list("A", {}, {}, partition=True)], id="partition"),
        pytest.param(
            [_list("A", {"id": "node/x"}), _list("B", {"id": "node/x"})], id="group-id"
        ),
        pytest.param([_list("A", {"id": "groups/B.0"})], id="foreign-id"),
        pytest.param(
            [_list("A", {"entities": ["node/x"]}, {"entities": ["node/x"]})],
            id="shared-entity",
        ),
        pytest.param([_list("A", {}, {"name": "GROUP 0"})], id="name-in-list"),
        pytest.param(
            [_list("A", default=True), _list("B", default=True)], id="two-defaults"
        ),
        pytest.param(
            [_list("A", {"names": ["Asia"], "shared_names": ["ASIA"]})],
            id="name-and-shared-name",
        ),
        pytest.param(
            [
                _list("A", {"shared_names": ["Asia"]}, default=True),
                _list("B", {"name": "Asia"}),
            ],
            id="shared-name-in-publisher",
        ),
        pytest.param([_list("A", publisher="WHO")], id="publisher"),
        pytest.param([_list("A", {"names": ["un"]})], id="name-of-another-publisher"),
        pytest.param(
            [
                _list("A", {"members": [{"iso3": "COG", "label": "Congo"}]}),
                _list(
                    "B",
                    {
                        "name": "Other",
                        "members": [{"iso3": "FRA", "label": "Congo"}],
                    },
                ),
            ],
            id="label",
        ),
        pytest.param([_list("A"), _list("B")], id="name-in-publisher"),
    ],
)
def test_broken_rule_stops_the_compiler(lists):
    with pytest.raises(SourceFileError) as caught:
        _compile(*lists)
    assert len(caught.value.problems) == 1


@pytest.fixture
def workspace(tmp_path):
    """A folder with one list, as the compiler writes it."""
    folder = tmp_path / "groups"
    folder.mkdir()
    (folder / PUBLISHERS_FILE).write_text("- name: ASEAN\n")
    (folder / "README.md").write_text("Not a list.")
    write_list(load_list(SNAPSHOTS_DIR / "ASEAN.yaml"), folder)
    return {
        "directory": folder,
        "catalogue": tmp_path / "groups.json",
        "page": tmp_path / "page.md",
    }


_BRUNEI = "  - {iso3: BRN, from: 1984-01-07}\n"


@pytest.mark.parametrize(
    ("line", "place", "problem"),
    [
        ("  - {iso3: brn}", "{iso3: brn}, iso3", "[A-Z]"),
        ("  - {iso3: BRM}", "groups/ASEAN", "BRM"),
        ("  - {iso3: BRN, form: 1984-01-07}", "{iso3: BRN, form: ", "unknown key"),
        ("  - {iso3: BRN, from: 1984-13-07}", "from: 1984-13-07}, from", "month"),
        ("  - {iso3: BRN, from: 2001-01-01, until: 2000-01-01}", "until: ", "period"),
        ("  - {iso3: BRN, scheduled: true}", "scheduled: True}", "until"),
        ("  - {iso3: BRN, from: 1984-01-07, from: 1985-01-07}", "line {here}", "twice"),
        ("  - {iso3: BRN", "line {below}", "expected"),
        ("  - {iso3: BRN}  # Joined in 1984.", "line {here}", "comment"),
        ("licence: MIT", "line", ""),
    ],
)
def test_bad_list_file_is_reported_on_one_line(workspace, capsys, line, place, problem):
    path = workspace["directory"] / "ASEAN.yaml"
    before, after = path.read_text().split(_BRUNEI)
    here = before.count("\n") + 1
    place = place.replace("{here}", str(here)).replace("{below}", str(here + 1))
    text = f"{before}{line}\n{after}"
    path.write_text(text)
    for argv in ([], ["--check"]):
        assert compile_groups.main(argv, **workspace) == 1
        (reported,) = capsys.readouterr().err.splitlines()
        assert reported.startswith("ASEAN.yaml: ")
        assert place in reported
        assert problem in reported
    assert path.read_text() == text
    assert not workspace["catalogue"].exists()


def test_unknown_publisher_and_missing_field_are_reported_by_file(workspace, capsys):
    path = workspace["directory"] / "ASEAN.yaml"
    text = path.read_text()
    path.write_text(text.replace("publisher: ASEAN", "publisher: Nobody"))
    assert compile_groups.main([], **workspace) == 1
    assert capsys.readouterr().err.startswith("ASEAN.yaml: publisher: ")
    for field in ("licence", "reuse"):
        path.write_text(re.sub(f"{field}: .*\n", "", text))
        assert compile_groups.main([], **workspace) == 1
        assert capsys.readouterr().err.startswith(f"ASEAN.yaml: {field}: ")
    path.write_text(text)
    (workspace["directory"] / PUBLISHERS_FILE).write_text("")
    assert compile_groups.main([], **workspace) == 1
    assert "publishers.yaml: holds no list" in capsys.readouterr().err


def test_a_list_must_be_in_the_notice_under_its_terms(
    workspace, capsys, tmp_path, monkeypatch
):
    notice = tmp_path / "NOTICE.md"
    monkeypatch.setattr(group_snapshots, "NOTICE_PATH", notice)
    for text, status in (
        ("### Restricted: ask\n\n`ASEAN`\n\n### Open: CC0\n\n`AU`\n", 1),
        ("### Restricted: ask\n\n`AU`\n\n### Open: CC0\n\n`ASEAN`\n", 0),
    ):
        notice.write_text(text)
        assert compile_groups.main([], **workspace) == status
        assert workspace["catalogue"].exists() == (status == 0)
        assert ("NOTICE.md" in capsys.readouterr().err) == (status == 1)


def test_compiler_writes_list_files_in_the_standard_form(workspace, capsys):
    path = workspace["directory"] / "ASEAN.yaml"
    standard = path.read_bytes()
    assert compile_groups.main([], **workspace) == 0
    assert compile_groups.main(["--check"], **workspace) == 0

    moved = (
        path.read_text().replace(_BRUNEI, "") + '  - {"iso3": BRN, from: 1984-01-07}'
    )
    path.write_text(moved)
    capsys.readouterr()
    assert compile_groups.main(["--check"], **workspace) == 1
    message = capsys.readouterr().err
    assert "ASEAN.yaml" in message
    assert "scripts.build.compile_groups" in message
    assert path.read_text() == moved
    assert compile_groups.main([], **workspace) == 0
    assert path.read_bytes() == standard
    assert compile_groups.main(["--check"], **workspace) == 0


def test_publisher_names_are_unique():
    publishers = (*PUBLISHERS, PublisherSnapshot(name="Club", aliases=("oecd",)))
    with pytest.raises(SourceFileError):
        _compile(_list(), publishers=publishers)


def test_periods_and_partitions_are_half_open():
    history = _list(
        "A",
        _periods(("2000-01-01", "2010-01-01"), ("2015-01-01",)),
        _periods(("2010-01-01", "2015-01-01")),
        partition=True,
    )
    # One name in two lists is allowed unless both lists are the default.
    _compile(history, _list("B", publisher="UN", default=True))


def test_a_default_list_can_share_a_name_with_another_default_list():
    shared = _list("A", {"shared_names": ["Asia"]}, default=True)
    _compile(shared, _list("B", {"name": "Asia"}, publisher="UN", default=True))


def test_lists_of_a_publisher_can_share_a_name_that_is_shared_in_both():
    # A record of one of them has the name too.
    one, other = ({"name": n, "shared_names": ["Asia"]} for n in ("One", "Other"))
    names = {"groups/A.0": ("ASIA",)}
    _compile(_list("A", one), _list("B", other), matchable_names=names)
    # So is the name of the group itself.
    asia = {"name": "Asia", "shared_names": ["Asia"]}
    _compile(_list("A", asia), _list("B", asia), matchable_names=names)


def test_a_refresh_keeps_shared_names(tmp_path):
    old = _list("A", {"code": "1", "shared_names": ["Asia"]})
    fresh = _list("A", {"code": "1", "members": [FRANCE, {"iso3": "COG"}]})
    merged = next_snapshot(old, fresh, today=date(2020, 6, 1))
    assert len(merged.groups[0].members) == 2
    loaded = load_list(write_list(merged, tmp_path))
    assert loaded.groups[0].shared_names == ("Asia",)


@pytest.mark.parametrize(
    ("periods", "single"),
    [
        ([()], True),
        ([("2020-01-01",)], True),
        # The member leaves after the list was read.
        ([("2019-01-01", "2030-01-01")], True),
        ([("2020-01-02",)], False),
        ([(None, "2020-01-02")], False),
    ],
)
def test_a_list_without_a_past_change_has_a_single_edition(periods, single):
    (compiled,) = json.loads(_compile(_list("A", _periods(*periods))))["lists"]
    assert compiled.get("single_edition", False) is single


def test_overdue_lists_are_those_past_their_check_date():
    current = _list("A", check_after="2021-01-02")
    due = _list("B", check_after="2021-01-01")
    fixed = _list("C", fixed=True, check_after=None, published=None)
    assert overdue_lists([current, due, fixed], today=date(2021, 1, 1)) == (due,)


def test_groups_can_be_built_from_field_names():
    member = MemberSnapshot(iso3="FRA", valid_from=date(2001, 1, 1))
    group = GroupSnapshot(id="groups/A", name="A", members=(member,))
    assert "from: 2001-01-01" in dump_list(
        _list("A").model_copy(update={"groups": (group,)})
    )
