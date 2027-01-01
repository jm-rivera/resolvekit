"""Verified augmentation through the public resolver."""

from __future__ import annotations

import sqlite3
import warnings
from contextlib import ExitStack, closing
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from resolvekit import Resolver
from resolvekit._core.errors import OverlayConstraintError, RecordsError
from resolvekit.errors import ResolvekitWarning


def _paths(resolver: Resolver, domain: str = "custom") -> list[Path]:
    return [
        pack.base_path
        for pack in [*resolver._loaded_modules[domain], *resolver._loaded_overlays]
    ]


def test_same_system_keeps_lookup_and_enrichment_columns_separate() -> None:
    with (
        Resolver.from_records(
            [{"name": "Copper Finch", "sku": "CF17"}],
            name="name",
            codes=["sku"],
            cache=False,
            warm=False,
        ) as base,
        base.augment(
            [{"prior_sku": "CF17", "new_sku": "X123", "label": "Sunbird"}],
            link_on=["sku"],
            columns={"sku": "prior_sku"},
            add_codes={"sku": "new_sku"},
            add_aliases="label",
            cache=False,
        ) as child,
    ):
        assert child.resolve_id("CF17", from_system="sku") == "custom/0"
        assert child.resolve_id("X123", from_system="sku") == "custom/0"
        assert child.resolve("Sunbird", to="name") == "Copper Finch"
        assert child.resolve("Sunbird", to="sku") == "X123"


def test_numeric_link_uses_both_iso_numeric_spellings_after_reopen() -> None:
    with (
        Resolver.from_records(
            [{"name": "Afghanistan", "iso_numeric": "004"}],
            domain="geo",
            name="name",
            codes=["iso_numeric"],
            cache=False,
            warm=False,
        ) as base,
        ExitStack() as stack,
    ):
        report = base.augment(
            [{"iso_numeric": 4.0, "inventory": "country-one"}],
            link_on=["iso_numeric"],
            add_codes=["inventory"],
            return_report=True,
            cache=False,
        )
        child = stack.enter_context(report.resolver)
        assert report.linked == 1
        reopened = stack.enter_context(
            Resolver.from_datapacks(datapack_paths=_paths(child, "geo"), warm=False)
        )
        for resolver in (child, reopened):
            assert (
                resolver.resolve_id("country-one", from_system="inventory") == "geo/0"
            )
            for value in ("004", "4"):
                assert resolver.resolve_id(value, from_system="iso_numeric") == "geo/0"


def test_numeric_link_collision_stops_before_later_unique_key() -> None:
    with Resolver.from_records(
        [
            {"name": "Afghanistan", "iso_numeric": "004", "iso3": "AFG"},
            {"name": "Andorra", "iso_numeric": "4", "iso3": "AND"},
        ],
        domain="geo",
        name="name",
        codes=["iso_numeric", "iso3"],
        cache=False,
        warm=False,
    ) as base:
        report = base.augment(
            [{"name": "New Country", "iso_numeric": 4, "iso3": "AFG"}],
            link_on=["iso_numeric", "iso3"],
            on_miss="mint",
            return_report=True,
            cache=False,
        )
        with report.resolver:
            assert (report.linked, report.minted, report.ambiguous) == (0, 0, 1)


def test_count_actual_actions_and_reuse_report(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    with Resolver.from_records(
        [
            {"name": "Copper Finch", "sku": "CF17", "group": "birds"},
            {"name": "Silver Fox", "sku": "SF18", "group": "birds"},
        ],
        name="name",
        codes=["sku", "group"],
        cache=False,
        warm=False,
    ) as base:
        rows = [
            {"sku": "CF17", "label": "Sunbird"},
            {"sku": "ZZ9", "label": "Zebra"},
            {"group": "birds", "sku": "SF18", "label": "Ambiguous"},
            {"name": "Missing lookup"},
        ]
        reports = [
            base.augment(
                rows,
                link_on=["group", "sku"],
                add_aliases="label",
                on_miss="mint",
                return_report=True,
            )
            for _ in range(2)
        ]
        with reports[0].resolver, reports[1].resolver:
            for report in reports:
                assert (
                    report.linked,
                    report.minted,
                    report.skipped,
                    report.ambiguous,
                ) == (
                    1,
                    1,
                    1,
                    1,
                )
                assert [error.partition(":")[0] for error in report.errors] == [
                    "record 2 (group='birds', sku='SF18')",
                    "record 3",
                ]
                assert "custom/0, custom/1" in report.errors[0]
                assert report.resolver.resolve("Sunbird", to="name") == "Copper Finch"
                minted = report.resolver.resolve_id("ZZ9", from_system="sku")
                assert minted is not None and minted != "custom/0"
            assert reports[0].errors == reports[1].errors
            assert _paths(reports[0].resolver) == _paths(reports[1].resolver)


def test_name_roles_and_list_aliases_preserve_visible_name() -> None:
    rows = [
        {
            "product_name": "Copper Finch",
            "name": "Silver Fox",
            "alias": ["Sunbird", "SUNBIRD"],
        },
        {"name": "Copper Finch", "alias": "Sunbird"},
    ]
    with Resolver.from_records(
        [{"name": "Copper Finch"}, {"name": "Silver Fox"}],
        name="name",
        cache=False,
        warm=False,
    ) as base:
        report = base.augment(
            rows,
            link_on=["name"],
            columns={"name": "product_name"},
            add_aliases="alias",
            cache=False,
            return_report=True,
        )
        with report.resolver as child:
            assert report.linked == 2
            assert child.entity("custom/0").aliases == ["Sunbird"]
            assert child.resolve("Sunbird", to="name") == "Copper Finch"
            assert child.entity("custom/1").aliases == []


def test_bare_name_and_legacy_name_fallback_are_distinct() -> None:
    with (
        Resolver.from_records(
            [{"name": "Copper Finch"}], name="name", cache=False, warm=False
        ) as base,
        ExitStack() as stack,
    ):
        bare = base.augment(
            [{"name": "Copper Finch", "note": "bare name"}],
            link_on=["name"],
            add_attrs=["note"],
            return_report=True,
            cache=False,
        )
        bare_child = stack.enter_context(bare.resolver)
        assert bare.linked == 1
        assert bare_child.entity("custom/0").attributes["note"] == "bare name"

        report = base.augment(
            [
                {"name": "Silver Fox", "alias": "Copper Finch", "note": "must skip"},
                {"name": " ", "alias": "Copper Finch", "note": "legacy alias fallback"},
            ],
            link_on=["name"],
            add_aliases="alias",
            add_attrs=["note"],
            return_report=True,
            cache=False,
        )
        child = stack.enter_context(report.resolver)
        assert (report.linked, report.skipped) == (1, 1)
        assert child.entity("custom/0").attributes["note"] == "legacy alias fallback"


def test_missing_lookup_columns_skip_with_diagnostics_or_raise() -> None:
    with Resolver.from_records(
        [{"name": "Copper Finch", "sku": "CF17"}],
        name="name",
        codes=["sku"],
        cache=False,
        warm=False,
    ) as base:
        rows = [{"name": "Silver Fox", "alias": "Fox"}]
        report = base.augment(
            rows, link_on=["sku"], add_aliases="alias", return_report=True, cache=False
        )
        with report.resolver:
            assert (report.linked, report.minted, report.skipped) == (0, 0, 1)
            assert report.errors
        with pytest.raises(ValueError, match="link key"):
            base.augment(rows, link_on=["sku"], on_miss="error", cache=False)


def test_lookup_only_columns_are_not_written_on_enrichment() -> None:
    with (
        Resolver.from_records(
            [{"name": "Copper Finch", "sku": "CF17"}],
            name="name",
            codes=["sku"],
            cache=False,
            warm=False,
        ) as base,
        base.augment(
            [
                {"prior_sku": "CF17", "label": "Sunbird", "note": "linked"},
                {"prior_sku": "ZZ9", "replacement": "ZB1", "label": "Zebra"},
            ],
            link_on=["sku"],
            columns={"sku": "prior_sku"},
            add_aliases="label",
            add_codes={"sku": "replacement"},
            add_attrs="rest",
            on_miss="mint",
            cache=False,
        ) as child,
    ):
        assert child.entity("custom/0").attributes == {"note": "linked"}
        minted_id = child.resolve_id("ZB1", from_system="sku")
        assert minted_id is not None
        assert child.resolve_id("ZZ9", from_system="sku") is None
        with closing(sqlite3.connect(_paths(child)[-1] / "entities.sqlite")) as conn:
            assert conn.execute(
                "SELECT entity_id, system, value FROM codes"
            ).fetchall() == [(minted_id, "sku", "ZB1")]


def test_name_sentinel_coexists_with_code_system_named_dunder_name() -> None:
    with Resolver.from_records(
        [{"name": "Copper Finch", "__name__": "CF17"}],
        name="name",
        codes=["__name__"],
        cache=False,
        warm=False,
    ) as base:
        report = base.augment(
            [
                {"name": "Other", "__name__": "CF17", "first": 1, "shared": 1},
                {"name": "Copper Finch", "__name__": False, "second": 2, "shared": 1},
                {"name": "Missing", "__name__": True},
            ],
            link_on=["name", "__name__"],
            add_attrs="rest",
            on_miss="mint",
            return_report=True,
            cache=False,
        )
        with report.resolver as child:
            assert (report.linked, report.minted, report.skipped) == (2, 0, 1)
            assert report.errors and "Invalid link key" in report.errors[0]
            assert child.entity("custom/0").attributes == {
                "first": 1,
                "second": 2,
                "shared": 1,
            }


def test_visible_and_sibling_explicit_mints_conflict() -> None:
    with (
        Resolver.from_records(
            [{"name": "Copper Finch", "sku": "CF17"}],
            name="name",
            codes=["sku"],
            cache=False,
            warm=False,
        ) as base,
        ExitStack() as stack,
    ):
        with pytest.raises(ValueError, match="custom/0"):
            base.augment(
                {"0": {"name": "Zebra", "sku": "ZZ9"}},
                link_on=["sku"],
                on_miss="mint",
                cache=False,
            )

        siblings = [
            stack.enter_context(
                base.augment(
                    {"extra": {"name": name, "sku": sku}},
                    link_on=["sku"],
                    on_miss="mint",
                    cache=False,
                )
            )
            for name, sku in (("Zebra", "ZZ9"), ("Quail", "QU8"))
        ]
        for left, right in (siblings, reversed(siblings)):
            with pytest.raises(OverlayConstraintError, match="custom/extra"):
                Resolver.from_datapacks(
                    datapack_paths=[*_paths(left), _paths(right)[-1]], warm=False
                )


def test_generated_sibling_mints_have_distinct_stable_ids() -> None:
    with (
        Resolver.from_records(
            [{"name": "Copper Finch", "sku": "CF17"}],
            name="name",
            codes=["sku"],
            cache=False,
            warm=False,
        ) as base,
        ExitStack() as stack,
    ):
        rows = [{"name": "Zebra", "sku": "ZZ9"}, {"name": "Quail", "sku": "QU8"}]
        zebra, quail, zebra_copy = [
            stack.enter_context(
                base.augment([row], link_on=["sku"], on_miss="mint", cache=False)
            )
            for row in [*rows, rows[0]]
        ]
        zebra_id = zebra.resolve_id("ZZ9", from_system="sku")
        quail_id = quail.resolve_id("QU8", from_system="sku")
        assert len({zebra_id, quail_id, "custom/0", None}) == 4
        assert zebra_copy.resolve_id("ZZ9", from_system="sku") == zebra_id
        for left, right in ((zebra, quail), (quail, zebra)):
            with Resolver.from_datapacks(
                datapack_paths=[*_paths(left), _paths(right)[-1]], warm=False
            ) as reopened:
                assert reopened.resolve_id("ZZ9", from_system="sku") == zebra_id
                assert reopened.resolve_id("QU8", from_system="sku") == quail_id


def test_numeric_codes_round_trip_after_write_and_reopen(tmp_path, monkeypatch):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    with Resolver.from_records(
        [{"name": "Finch", "sku": 4.0}, {"name": "Crow", "sku": "4.0"}],
        name="name",
        codes=["sku"],
        warm=False,
    ) as base:
        assert base.resolve(4.0, from_system="sku", to="name") == "Finch"
        assert base.resolve("4.0", from_system="sku", to="name") == "Crow"
        rows = [
            {"sku": 4.0, "inventory": 10.0},
            {"sku": 5.0, "name": "Raven", "inventory": 11.0},
        ]
        for _ in range(2):
            report = base.augment(
                rows,
                link_on=["sku"],
                add_codes=["sku", "inventory"],
                on_miss="mint",
                return_report=True,
            )
            with (
                report.resolver as child,
                Resolver.from_datapacks(
                    datapack_paths=_paths(child), warm=False
                ) as fresh,
            ):
                assert (report.linked, report.minted) == (1, 1)
                for r in child, fresh:
                    assert r.bulk(
                        values=[4, 5.0, "4.0"], from_system="sku", to="name"
                    ) == ["Finch", "Raven", "Crow"]
                    assert r.bulk(
                        values=[10.0, 11], from_system="inventory", to="name"
                    ) == ["Finch", "Raven"]


def test_repeated_explicit_id_counts_rows_and_keeps_one_creation():
    with Resolver.from_records(
        [{"name": "Finch", "sku": "A"}],
        name="name",
        codes=["sku"],
        warm=False,
        cache=False,
    ) as base:
        report = base.augment(
            [
                {"key": "shared", "sku": "b", "name": "Crow"},
                {"key": "shared", "sku": "B", "name": "Crow"},
            ],
            columns={"id": "key"},
            link_on=["sku"],
            on_miss="mint",
            return_report=True,
            cache=False,
        )
        with report.resolver as child:
            assert report.minted == 2
            assert child._loaded_overlays[0].metadata.byod.created_ids == (
                "custom/shared",
            )
            assert child.resolve("B", from_system="sku", to="name") == "Crow"


def test_an_output_code_wins_over_the_link_code_of_another_row():
    row = {"key": "k", "name": "Crow", "previous": "P", "new": ""}
    given = row | {"new": "N"}
    options = {
        "columns": {"id": "key", "sku": "previous"},
        "link_on": ["sku"],
        "add_codes": {"sku": "new"},
        "on_miss": "mint",
        "cache": False,
    }
    with Resolver.from_records(
        [{"sku": "A", "name": "Rook"}], name="name", codes=["sku"], cache=False
    ) as base:
        for rows in ([row, given], [given, row]):
            with base.augment(rows, **options) as own:
                assert own.resolve("Crow", to="sku") == "N"
        with pytest.raises(RecordsError) as caught:
            base.augment([row, row | {"previous": "Q"}], **options)
        assert [problem.row for problem in caught.value.problems] == [1]


def test_invalid_collection_link_key_has_same_diagnostic_on_cache_hit(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    with Resolver.from_records(
        [{"name": "Finch", "sku": "A"}], name="name", codes=["sku"], warm=False
    ) as base:
        errors = []
        for value, cache in [((), False), ([], True), ((), True)]:
            report = base.augment(
                [{"name": "Raven", "sku": value}],
                link_on=["name", "sku"],
                on_miss="mint",
                return_report=True,
                cache=cache,
            )
            with report.resolver:
                assert (report.skipped, report.minted) == (1, 0)
                assert report.errors
                errors.append(report.errors)
        assert errors[0] == errors[1] == errors[2]


def test_words_of_added_names_hide_no_loaded_name() -> None:
    with (
        Resolver.lite() as countries,
        countries.augment(
            [{"name": "Columbia Road Clinic"}],
            link_on=["name"],
            on_miss="mint",
            cache=False,
        ) as augmented,
    ):
        for resolver in (countries, augmented):
            assert resolver.resolve("Columbia").entity_id == "country/COL"
        clinic = augmented.resolve("Columbia Road Clinic").entity_id
        assert clinic is not None
        assert augmented.resolve("Columbia Raod Clinic").entity_id == clinic


def test_dates_apply_to_new_entities_and_not_to_linked_ones(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    options = {
        "link_on": ["name"],
        "columns": {"id": "key"},
        "add_aliases": "alias",
        "valid_from": "start",
        "on_miss": "mint",
    }
    rows = [
        {
            "name": "Copper Finch",
            "key": None,
            "alias": "Sunbird",
            "start": "2020-01-01",
        },
        {"name": "Tern Tools", "key": "t", "alias": "Tern", "start": None},
        {"name": "Tern Tools", "key": "t", "alias": "Terns", "start": "2015-01-01"},
    ]
    with Resolver.from_records(
        [{"name": "Copper Finch", "key": "c", "end": "2030-01-01"}],
        name="name",
        id="key",
        valid_until="end",
        warm=False,
    ) as base:
        # The second build comes from the cache.
        for _ in range(2):
            with (
                pytest.warns(ResolvekitWarning, match="1 of 3 rows have dates"),
                base.augment(rows, **options) as grown,
            ):
                linked = grown.entity("custom/c")
                assert linked.valid_from is None
                assert linked.valid_until == date(2030, 1, 1)
                assert grown.entity("custom/t").valid_from == date(2015, 1, 1)
                early = {"as_of": "2010-01-01"}
                assert grown.resolve_id("Sunbird", context=early) == "custom/c"
                assert grown.resolve_id("Tern", context=early) is None
        other = {"name": "Tern Tools", "key": "t", "start": "2016-01-01"}
        with pytest.raises(RecordsError) as caught:
            base.augment([*rows[1:], other], **options)
        assert [(p.row, p.code) for p in caught.value.problems] == [(2, "repeated_id")]


def test_a_name_links_only_to_an_entity_of_the_same_time() -> None:
    options = {"link_on": ["name"], "valid_from": "start", "cache": False}
    with Resolver.from_records(
        [{"name": "Uhuru Clinic", "key": "c", "end": "2019-01-01", "sku": "U1"}],
        name="name",
        id="key",
        codes=["sku"],
        valid_until="end",
        cache=False,
        warm=False,
    ) as base:
        # The end is the first day on which the old clinic does not hold.
        for start, linked in {"2018-12-31": 1, None: 1, "2019-01-01": 0}.items():
            row = {"name": "Uhuru Clinic", "key": "n", "start": start}
            report = base.augment(
                [row],
                columns={"id": "key"},
                on_miss="mint",
                return_report=True,
                **options,
            )
            with report.resolver as grown:
                assert (report.linked, report.minted) == (linked, 1 - linked)
                later = {"as_of": "2020-01-01"}
                found = grown.resolve_id("Uhuru Clinic", context=later)
                assert found == (None if linked else "custom/n")
        # The report says why a known name did not link.
        row = {"name": "Uhuru Clinic", "key": "n", "start": "2019-01-01"}
        report = base.augment(
            [row], columns={"id": "key"}, return_report=True, **options
        )
        with report.resolver:
            assert "custom/c" in str(report.errors)
        # A code names one record over time, also under another name.
        row = {"name": "Jamhuri Clinic", "sku": "U1", "start": "2019-01-01"}
        report = base.augment(
            [row], **(options | {"link_on": ["sku"]}), return_report=True
        )
        with report.resolver:
            assert report.linked == 1


def _clinics(**options: Any) -> Resolver:
    return Resolver.from_records(
        [
            {"id": "1", "name": "Amani", "mfl": "100", "beds": 5},
            {"id": "2", "name": "Upendo", "mfl": None, "beds": 7},
            {"id": "3", "name": "Tumaini", "mfl": "300", "beds": 9},
            {"id": "4", "name": "Tumaini", "mfl": "400", "beds": 9},
        ],
        name="name",
        id="id",
        codes=["mfl"],
        attrs=["beds"],
        cache=False,
        **options,
    )


def test_a_name_does_not_link_a_row_to_an_entity_with_another_code() -> None:
    rows = [
        {"mfl": "999", "name": "Amani", "beds": 2},
        {"mfl": "200", "name": "Upendo", "beds": 8},
    ]
    options: dict[str, Any] = {
        "link_on": ["mfl", "name"],
        "add_codes": ["mfl"],
        "add_attrs": ["beds"],
        "return_report": True,
        "cache": False,
    }
    with _clinics() as base:
        report = base.augment(rows, on_miss="mint", **options)
        with report.resolver as grown:
            assert (report.linked, report.minted) == (1, 1)
            old = grown.entity("custom/1")
            assert (old.codes_dict, old.attributes) == ({"mfl": "100"}, {"beds": 5})
            assert grown.resolve_id("999", from_system="mfl") != "custom/1"
            # An entity without a code of the system takes the row's.
            assert grown.resolve_id("200", from_system="mfl") == "custom/2"
        with pytest.warns(ResolvekitWarning, match="custom/1"):
            report = base.augment(rows, **options)
        with report.resolver:
            assert (report.linked, report.skipped) == (1, 1)
        # The name alone still links, whatever the code.
        report = base.augment(rows, **options | {"link_on": ["name"]})
        with report.resolver:
            assert report.linked == 2


def test_augment_warns_about_rows_that_it_leaves_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    rows = [{"name": "Amani"}, {"name": "Tumaini"}, {"name": "Furaha"}]
    with _clinics() as base:
        for _ in ("built", "cached"):
            with pytest.warns(ResolvekitWarning, match="Tumaini"):
                base.augment(rows, link_on=["name"], on_miss="mint").close()
        # on_miss="skip" asks to leave out a row that matches nothing.
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            base.augment([rows[0], rows[2]], link_on=["name"]).close()
