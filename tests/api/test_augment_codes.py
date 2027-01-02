"""Codes that augment() replaces, or that two entities have."""

from __future__ import annotations

import warnings

import pytest

from resolvekit import ResolvekitWarning, Resolver


@pytest.fixture
def schools() -> Resolver:
    return Resolver.from_records(
        [
            {"sid": "S1", "name": "Hill School", "regno": "001", "head": "Wanjiru"},
            {"sid": "S2", "name": "Lake School", "regno": "002", "head": "Otieno"},
        ],
        name="name",
        id="sid",
        domain="school",
        codes=["regno"],
        attrs=["head"],
        cache=False,
    )


@pytest.fixture
def corrected(schools: Resolver) -> Resolver:
    """The schools after a correction of the code of S1 from 001 to 009."""
    return schools.augment(
        [{"regno": "001", "new": "009"}],
        link_on=["regno"],
        add_codes={"regno": "new"},
        cache=False,
    )


@pytest.mark.parametrize("cache", [False, True])
def test_a_reissued_code_creates_a_new_entity(
    corrected: Resolver,
    cache: bool,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    row = {"sid": "S3", "regno": "001", "name": "River School", "head": "Achieng"}
    # The second call reads the report from the cache.
    for _ in range(2):
        with pytest.warns(ResolvekitWarning, match="school/S1"):
            report = corrected.augment(
                [row],
                link_on=["regno"],
                columns={"id": "sid"},
                add_attrs=["head"],
                on_miss="mint",
                return_report=True,
                cache=cache,
            )
        assert (report.linked, report.minted, len(report.errors)) == (0, 1, 1)
    resolver = report.resolver
    assert resolver.resolve_id("River School") == "school/S3"
    assert resolver.entity("school/S1").attributes["head"] == "Wanjiru"
    # Also without a system, and as a code of the caller's own data.
    assert resolver.resolve_id("001", from_system="regno") == "school/S3"
    assert resolver.resolve_id("001") == "school/S3"
    assert resolver.resolve_id("009") == "school/S1"


@pytest.mark.parametrize(
    ("row", "warns"),
    [
        ({"sid": "S3", "name": "River School"}, True),
        ({"sid": "S1", "name": "River School"}, False),  # the school has a new name
        ({"sid": "school/S1", "name": "River School"}, False),
        ({"sid": "S3", "name": "HILL SCHOOL"}, False),  # the table has its own IDs
    ],
    ids=["another-record", "another-name", "whole-id", "another-id"],
)
def test_a_current_code_of_an_unlike_record_is_reported(
    schools: Resolver, row: dict, warns: bool
) -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        report = schools.augment(
            [{"regno": "001", "head": "Achieng", **row}],
            link_on=["regno", "name"],
            columns={"id": "sid"},
            add_attrs=["head"],
            on_miss="mint",
            return_report=True,
            cache=False,
        )
    assert (report.linked, len(report.errors), len(caught)) == (1, warns, warns)
    assert all("school/S1" in message for message in report.errors)


def test_a_replaced_code_still_finds_its_entity(corrected: Resolver) -> None:
    assert corrected.resolve_id("001", from_system="regno") == "school/S1"


def test_a_replaced_code_links_only_with_another_key(corrected: Resolver) -> None:
    row = {"regno": "001", "name": "Hill School", "head": "Achieng"}
    with pytest.warns(ResolvekitWarning, match="school/S1"):
        alone = corrected.augment(
            [row],
            link_on=["regno"],
            add_attrs=["head"],
            return_report=True,
            cache=False,
        )
    assert (alone.linked, alone.skipped) == (0, 1)

    confirmed = corrected.augment(
        [row],
        link_on=["regno", "name"],
        add_attrs=["head"],
        return_report=True,
        cache=False,
    )
    assert confirmed.linked == 1
    assert confirmed.resolver.entity("school/S1").attributes["head"] == "Achieng"


def test_a_code_that_was_given_back_links_again(corrected: Resolver) -> None:
    restored = corrected.augment(
        [{"regno": "009", "new": "001"}],
        link_on=["regno"],
        add_codes={"regno": "new"},
        cache=False,
    )
    report = restored.augment(
        [{"regno": "001", "head": "Achieng"}],
        link_on=["regno"],
        add_attrs=["head"],
        return_report=True,
        cache=False,
    )
    assert report.linked == 1


@pytest.mark.parametrize(
    ("rows", "named"),
    [
        ([{"regno": "001", "new": "002"}], [("record 0", "school/S2")]),
        (
            [
                {"regno": "001", "new": "010"},
                {"regno": "007", "new": "010", "name": "River School"},
            ],
            [("record 0", "school/"), ("record 1", "school/S1")],
        ),
    ],
    ids=["code-of-a-loaded-entity", "code-of-another-row"],
)
def test_a_code_that_two_entities_have_is_reported(
    schools: Resolver, rows: list[dict], named: list[tuple[str, str]]
) -> None:
    with pytest.warns(ResolvekitWarning, match="ambiguous"):
        report = schools.augment(
            rows,
            link_on=["regno"],
            add_codes={"regno": "new"},
            on_miss="mint",
            return_report=True,
            cache=False,
        )
    assert len(report.errors) == len(named)
    for message, (record, entity_id) in zip(report.errors, named, strict=True):
        assert message.startswith(record)
        assert entity_id in message


def _register(system: str, code: str) -> Resolver:
    return Resolver.from_records(
        [{"id": "a", "name": "Acme", system: code}],
        name="name",
        id="id",
        domain="firm",
        codes=[system],
        cache=False,
    )


@pytest.mark.parametrize(
    ("system", "old", "other", "new"),
    [
        ("m49", "004", "900", "4"),
        ("m49", "4", "900", "004"),
        ("sec:cik", "0000320193", "77", "320193"),
        ("sec:cik", "320193", "77", "0000320193"),
    ],
)
def test_a_reissued_code_can_have_another_spelling(
    system: str, old: str, other: str, new: str
) -> None:
    moved = _register(system, old).augment(
        [{system: old, "new": other}],
        link_on=[system],
        add_codes={system: "new"},
        cache=False,
    )
    with pytest.warns(ResolvekitWarning, match="firm/a"):
        resolver = moved.augment(
            [{"id": "b", "name": "Borealis", system: new}],
            link_on=[system],
            columns={"id": "id"},
            on_miss="mint",
            cache=False,
        )
    assert resolver.resolve_id(old, from_system=system) == "firm/b"
    assert resolver.resolve_id(new, from_system=system) == "firm/b"


def test_two_spellings_of_a_shared_code_are_reported() -> None:
    with pytest.warns(ResolvekitWarning, match="ambiguous"):
        report = _register("m49", "900").augment(
            [
                {"id": "b", "name": "Borealis", "m49": "77"},
                {"id": "c", "name": "Cobalt", "m49": "077"},
            ],
            link_on=["m49"],
            columns={"id": "id"},
            on_miss="mint",
            return_report=True,
            cache=False,
        )
    assert len(report.errors) == 2


def test_a_code_without_an_entity_finds_the_last_one_that_had_it(
    corrected: Resolver,
) -> None:
    resolver = corrected
    for code, new in [("002", "001"), ("001", "011")]:
        resolver = resolver.augment(
            [{"regno": code, "new": new}],
            link_on=["regno"],
            add_codes={"regno": "new"},
            cache=False,
        )
    assert resolver.resolve_id("001", from_system="regno") == "school/S2"


@pytest.mark.parametrize("spelling", ["4", "004"])
def test_the_last_entity_can_have_had_another_spelling(spelling: str) -> None:
    resolver = Resolver.from_records(
        [
            {"id": "a", "name": "Alpha Mill", "m49": "004"},
            {"id": "b", "name": "Beta Quay", "m49": "005"},
        ],
        name="name",
        id="id",
        domain="firm",
        codes=["m49"],
        cache=False,
    )
    for name, code in [("Alpha Mill", "900"), ("Beta Quay", "4"), ("Beta Quay", "901")]:
        resolver = resolver.augment(
            [{"name": name, "m49": code}],
            link_on=["name"],
            add_codes=["m49"],
            cache=False,
        )
    assert resolver.resolve_id(spelling, from_system="m49") == "firm/b"


def test_entities_can_swap_codes_without_a_warning(schools: Resolver) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        swapped = schools.augment(
            [{"regno": "001", "new": "002"}, {"regno": "002", "new": "001"}],
            link_on=["regno"],
            add_codes={"regno": "new"},
            cache=False,
        )
        # A code that an entity has already is not new.
        swapped.augment(
            [{"regno": "001", "new": "001"}],
            link_on=["regno"],
            add_codes={"regno": "new"},
            cache=False,
        )
    assert swapped.resolve_id("001", from_system="regno") == "school/S2"
    assert swapped.resolve_id("002", from_system="regno") == "school/S1"


def test_another_spelling_of_a_code_does_not_replace_it() -> None:
    base = Resolver.from_records(
        [{"id": "a", "name": "Acme", "sec:cik": "0000320193"}],
        name="name",
        id="id",
        domain="org",
        codes=["sec:cik"],
        cache=False,
    )
    shorter = base.augment(
        [{"sec:cik": "320193"}], link_on=["sec:cik"], add_codes=["sec:cik"], cache=False
    )
    report = shorter.augment(
        [{"sec:cik": "0000320193", "desk": "US"}],
        link_on=["sec:cik"],
        add_attrs=["desk"],
        return_report=True,
        cache=False,
    )
    assert report.linked == 1
