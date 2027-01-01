"""Public parse decisions must be independent of display, batching and hit order."""

import sqlite3
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from resolvekit import Resolver, ResolverSpec
from resolvekit._core.model import ReasonCode
from resolvekit._core.parse.automaton import PackAutomaton
from resolvekit.capabilities import FuzzyMatching
from resolvekit.errors import ResolvekitWarning
from resolvekit.specs import Column, EntityType, RecordSource


def documents():
    return Resolver.from_records(
        [
            {"name": "Amber Field", "kind": "custom.land"},
            {"name": "Amber Field North", "kind": "custom.route"},
            {"name": "Alps Xavier", "kind": "custom.route"},
        ],
        name="name",
        entity_type=Column("kind"),
        warm=False,
        cache=False,
    )


def test_valid_mentions_win_after_word_boundaries_and_type_selection():
    with documents() as resolver:
        result = resolver.parse("Å. Amber Field Northbound. Amber Field North.")
        assert [(hit.start, hit.surface) for hit in result.entities] == [
            (3, "Amber Field"),
            (27, "Amber Field North"),
        ]
        for parse in (
            lambda **kw: resolver.parse("Amber Field North and Alps Xavier", **kw),
            lambda **kw: resolver.parse_bulk(
                values=["Amber Field North and Alps Xavier"], **kw
            ),
        ):
            scoped = parse(context={"entity_types": ["custom.land"]}, include_nil=True)
            # "Amber Field" is part of a longer name that is out of scope.
            assert not scoped.entities
        land = resolver.parse(
            "Amber Field Northbound", context={"entity_types": ["custom.land"]}
        )
        assert [hit.entity_id for hit in land.entities] == ["custom/0"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Visited Northern Ireland", []),
        ("Visited Northern Ireland, then Ireland", ["country/IRL"]),
        ("Drove across South America", []),
        ("Teams from Australia and New Zealand", ["country/AUS", "country/NZL"]),
    ],
)
def test_country_scope_leaves_out_parts_of_longer_names(text, expected):
    with Resolver.from_modules(
        module_ids=["geo.countries", "geo.continents", "geo.regions"], warm=False
    ) as resolver:
        result = resolver.parse(text, context={"entity_types": ["geo.country"]})
        assert [hit.entity_id for hit in result.entities] == expected


PLACES = (
    "New Jersey",
    "Jersey",
    "Guinea",
    "ลาว",
    "ไอร์แลนด์",
    "マリ",
    "中国",
    "南",
    "لبنان",
    "AB",
    "上海",
    "海地",
    "捷克",
    "斯洛伐克",
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("他去中国和AB以南。中国 南", ["中国", "中国", "南"]),
        ("マリはマリアとソマリに会う", ["マリ"]),
        ("マリ・ABとAB・マリ", ["マリ", "マリ"]),
        ("マリ\u3099の話", []),
        ("ประเทศลาวและไอร์แลนด์ ลาวา ลาว์ เลาว", ["ลาว", "ไอร์แลนด์"]),
        ("قطر ولبنان", ["لبنان"]),
        ("وَلبنان", ["لبنان"]),
        ("قولبنان ولبنانية", []),
        ("AB大学 AB", ["AB"]),
        ("a Guinea pig from Guinea", ["Guinea"]),
        ("a new Guinea pigment", ["Guinea"]),
        ("NEW GUINEA, New  Guinea", []),
        ("New Jersey and Jersey", ["New Jersey", "Jersey"]),
        ("New-Guinea and a new-Guinea", ["Guinea"]),
        ("上海地铁、沿海地区", ["上海"]),
        ("海地方面、海地图书馆、海地区域", ["海地", "海地", "海地"]),
        ("捷克斯洛伐克", []),
    ],
)
def test_names_start_and_end_where_the_script_allows(text, expected):
    rows = [{"name": name} for name in PLACES]
    with Resolver.from_records(rows, name="name", warm=False, cache=False) as own:
        result = own.parse(text)
        assert [mention.surface for mention in result] == expected
        assert all(text[m.start : m.end] == m.surface for m in result)


def test_a_phrase_hides_a_country_unless_a_record_has_its_name():
    geo = Path(__file__).parents[2] / "src/resolvekit/_data/geo/countries"
    text = "Flights to New Jersey and the New Mexcio desert"
    with Resolver.from_datapacks(datapack_paths=[geo], warm=False) as resolver:
        for correct_spelling in (False, True):
            assert not resolver.parse(text, correct_spelling=correct_spelling).entities
        misspelt = "a new Mexcio policy; a new Irelnd; new Guinae policy"
        corrected = resolver.parse(misspelt, correct_spelling=True)
        assert [m.surface for m in corrected] == ["Mexcio", "Irelnd", "Guinae"]
        scope = {"entity_types": ["geo.country"]}
        assert not resolver.parse("Guinea pigs", context=scope).entities
        rows = [{"iso3": "USA", "state": "New Jersey"}]
        with resolver.augment(
            rows, link_on=["iso3"], add_aliases="state", cache=False
        ) as own:
            [mention] = own.parse(text)
            assert (mention.surface, mention.entity_id) == ("New Jersey", "country/USA")


@pytest.mark.parametrize("nil", [False, True])
def test_hidden_and_bulk_failures_are_kept(nil):
    with Resolver.from_records(
        [{"name": "Amber Field"}],
        name="name",
        warm=False,
        cache=False,
        capabilities=[FuzzyMatching()],
    ) as resolver:
        with patch.object(
            resolver._runner.store_for_domain("custom"),
            "iter_suggest_names",
            side_effect=OSError("unavailable"),
        ):
            single = resolver.parse("Amber Field", include_nil=nil)
            batch = resolver.parse_bulk(values=["Amber Field"], include_nil=nil)
        assert single._pack_failures == (("custom", (ReasonCode.INTERNAL_ERROR,)),)
        assert batch._pack_failures == single._pack_failures


def test_parse_budget_for_document_and_column():
    with documents() as resolver:
        for parsed in (
            resolver.parse("Amber Field", timeout=1e-20),
            resolver.parse_bulk(values=["Amber Field"] * 2, timeout=1e-20),
        ):
            assert not parsed.entities
            assert any(
                ReasonCode.TIMEOUT in reasons for _, reasons in parsed._pack_failures
            )
        with pytest.warns(ResolvekitWarning, match="dict"):
            resolver.parse_bulk(values={"Amber Field": "Alps Xavier"})


def test_default_timeout_does_not_limit_parsing():
    rows = [{"name": "Amber Field"}, {"name": "France"}]
    with Resolver.from_records(
        rows,
        name="name",
        entity_type=EntityType("geo.country"),
        warm=False,
        cache=False,
        default_timeout=1e-13,
    ) as resolver:
        with patch.object(
            resolver._resolve_flow,
            "resolve_row",
            wraps=resolver._resolve_flow.resolve_row,
        ) as observe:
            parsed = resolver.parse("Amber Field and France")
            batch = resolver.parse_bulk(values=["Amber Field", "France"])
        assert {call.kwargs["deadline"] for call in observe.call_args_list} == {None}
        assert [hit.entity_id for hit in parsed.entities] == ["custom/0", "custom/1"]
        assert parsed.entities[0].resolution.explain().entity_id == "custom/0"
        assert [hit.row_idx for hit in batch.entities] == [0, 1]
        assert not parsed.timed_out
        assert not batch.timed_out
        assert "timed_out" not in repr(parsed)


def test_default_timeout_does_not_limit_a_country_name_in_the_context():
    geo = Path(__file__).parents[2] / "src/resolvekit/_data/geo/countries"
    with Resolver.from_datapacks(
        datapack_paths=[geo], warm=False, default_timeout=1e-13
    ) as resolver:
        named = resolver.parse("Kenya", context={"country": "Kenya"})
        coded = resolver.parse("Kenya", context={"country": "KE"})
        assert [hit.entity_id for hit in named.entities] == ["country/KEN"]
        assert named == coded
        assert not named.timed_out
        # Without its accent, the name is found through another index.
        unaccented = resolver.parse("Kenya", context={"country": "Bresil"})
        assert unaccented == resolver.parse("Kenya", context={"country": "BR"})


@pytest.mark.parametrize("nil", [False, True])
def test_expired_timeout_drops_the_unfinished_mentions(nil):
    with documents() as resolver:
        resolver.parse("Amber Field")
        decide = resolver._resolve_flow.decide

        def slow_second(text, **kwargs):
            result = decide(text, **kwargs)
            if text == "Amber Field":
                time.sleep(max(0.0, kwargs["deadline"] - time.monotonic()) + 0.01)
            return result

        with patch.object(resolver._resolve_flow, "decide", slow_second):
            parsed = resolver.parse(
                "Alps Xavier and Amber Field. Amber Field North.",
                timeout=0.5,
                include_nil=nil,
            )
        assert [hit.entity_id for hit in parsed.entities] == ["custom/2"]
        assert [(hit.surface, hit.reason) for hit in parsed.dropped_spans] == [
            ("Amber Field", "lookup_failed"),
            ("Amber Field North", "lookup_failed"),
        ]
        assert parsed.timed_out
        assert "timed_out=True" in repr(parsed)
        assert "timed out" in parsed._repr_html_()


def test_names_found_at_the_deadline_are_not_looked_up():
    with documents() as resolver:
        resolver.parse("Amber Field")
        find = PackAutomaton.find

        def slow_find(self, *args, **kwargs):
            hits = find(self, *args, **kwargs)
            time.sleep(0.6)
            return hits

        store = resolver._runner.store_for_domain("custom")
        with (
            patch.object(PackAutomaton, "find", slow_find),
            patch.object(store, "entity_types_by_id") as read,
        ):
            parsed = resolver.parse("Amber Field", timeout=0.5)
        assert parsed.timed_out
        assert [hit.reason for hit in parsed.dropped_spans] == ["lookup_failed"]
        read.assert_not_called()


def test_repeated_mentions_reuse_decisions_under_a_timeout():
    with documents() as resolver:
        runner = resolver._resolve_flow._runner
        with patch.object(runner, "resolve", wraps=runner.resolve) as observe:
            parsed = resolver.parse("Amber Field. " * 20, timeout=60)
        assert len(parsed.entities) == 20
        assert observe.call_count == 1


@pytest.mark.parametrize("kind", ["int64", "float32"])
def test_numpy_scalar_timeouts(kind):
    timeout = getattr(pytest.importorskip("numpy"), kind)(60)
    with documents() as resolver:
        assert type(resolver._resolve_flow.budget(timeout)) is float
        assert resolver.resolve("Alps Xavier", timeout=timeout).entity_id == "custom/2"
        assert len(resolver.parse("Amber Field", timeout=timeout).entities) == 1
        assert resolver.suggest("Amber", timeout=timeout)


@pytest.mark.parametrize("timeout", [0, 0.0])
def test_spent_suggestion_budget_returns_nothing(timeout):
    with documents() as resolver:
        assert resolver.suggest("Amber", timeout=timeout) == []
        with pytest.raises(ValueError, match="timeout"):
            resolver.suggest("Amber", timeout=False)


@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), -1, True])
def test_invalid_budgets(timeout):
    with documents() as resolver:
        with pytest.raises(ValueError, match="timeout"):
            resolver.parse("Amber Field", timeout=timeout)
        with pytest.raises(ValueError, match="timeout"):
            resolver.suggest("Amber", timeout=timeout)


@pytest.mark.parametrize("fault", [OSError("offline"), sqlite3.OperationalError("I/O")])
def test_detector_pins_link_output_and_replay(fault):
    with Resolver.from_records(
        [{"name": "France"}],
        name="name",
        entity_type=EntityType("geo.country"),
        cache=False,
        warm=False,
    ) as source:
        geo = Path(__file__).parents[2] / "src/resolvekit/_data/geo/countries"
        with Resolver.from_datapacks(
            datapack_paths=[source._selection.bases[0].load_path, geo],
            warm=False,
        ) as resolver:
            for domain, expected in (
                ("geo", "country/FRA"),
                ("custom", "custom/0"),
                ("geo", "country/FRA"),
            ):
                (hit,) = resolver.parse("France", domain=domain, to="name").entities
                assert (hit.pack_id, hit.entity_id, hit.output) == (
                    domain,
                    expected,
                    "France",
                )
                assert hit.resolution.pack_id == domain
                assert hit.resolution.explain().normalized_text == "france"
            with patch.object(
                resolver._runner.store_for_domain("custom"),
                "entity_types_by_id",
                side_effect=fault,
            ):
                result = resolver.parse("France")
                assert [hit.pack_id for hit in result.entities] == ["geo"]
                assert result._pack_failures == (("custom", (ReasonCode.STORE_ERROR,)),)
                assert [(hit.pack_id, hit.reason) for hit in result.dropped_spans] == [
                    ("custom", "lookup_failed")
                ]


@pytest.mark.parametrize(
    ("read", "fault"),
    [
        ("store_for_domain", AttributeError("typo")),
        ("iter_names", AttributeError("typo")),
        ("iter_names", sqlite3.DatabaseError("malformed")),
        ("iter_names", OSError("offline")),
    ],
)
def test_a_fault_without_a_span_is_raised(read, fault):
    with Resolver.auto(domains=["geo"], warm=False) as resolver:
        assert resolver.parse("France").entities
        runner = resolver._runner
        broken = (
            runner if read == "store_for_domain" else runner.store_for_domain("geo")
        )
        with (
            patch.object(broken, read, side_effect=fault),
            pytest.raises(type(fault)),
        ):
            resolver.parse("Visited Gremany", correct_spelling=True)


def test_scoped_code_casing_only_considers_in_scope_owners():
    rows = [
        {"name": "Allowed", "kind": "custom.allowed", "alias": "XYZ"},
        {"name": "Excluded", "kind": "custom.excluded", "alias": "xyz"},
    ]
    with Resolver.from_records(
        rows,
        name="name",
        entity_type=Column("kind"),
        aliases="alias",
        warm=False,
        cache=False,
    ) as resolver:
        result = resolver.parse("xyz", context={"entity_types": ["custom.allowed"]})
        assert not result.entities
        assert result.dropped_spans[0].reason == "code_case_mismatch"


def test_bulk_parse_spans_share_deadline():
    with (
        documents() as resolver,
        patch.object(
            resolver._resolve_flow,
            "resolve_row",
            wraps=resolver._resolve_flow.resolve_row,
        ) as observe,
    ):
        resolver.parse_bulk(values=["Amber Field", "Alps Xavier"], timeout=10)
        assert len(observe.call_args_list) == 2
        a, b = observe.call_args_list
        assert a.kwargs["deadline"] is not None
        assert a.kwargs["deadline"] == b.kwargs["deadline"]


@pytest.mark.parametrize("domain", ["things", "org", "geo"])
def test_places_follow_the_same_rules_in_every_domain(domain):
    rows = [
        {"id": "africa", "name": "Africa", "kind": "geo.continent"},
        {"id": "kenya", "name": "Kenya", "kind": "geo.country"},
        {"id": "works", "name": "Kenya Works", "kind": "unit"},
    ]
    text = "Africa and Kenya Works and Kenya"
    with Resolver.from_records(
        rows,
        name="name",
        id="id",
        entity_type=Column("kind"),
        domain=domain,
        cache=False,
    ) as resolver:
        parsed = resolver.parse(text)
        countries = resolver.parse(text, context={"entity_types": ["geo.country"]})
        [continent] = resolver.parse(text, context={"entity_types": ["geo.continent"]})
    assert [entity.surface for entity in parsed] == ["Kenya Works", "Kenya"]
    # A continent is a mention only for a caller who names the type.
    assert continent.surface == "Africa"
    # Only the names of places are detected, so the longer one hides nothing.
    assert [entity.surface for entity in countries] == ["Kenya", "Kenya"]


def test_shared_name_of_equal_score_belongs_to_the_built_in_domain():
    spec = ResolverSpec(
        sources=[
            RecordSource(domain, domain=domain, name="name", id="id", cache=False)
            for domain in ("aid", "org")
        ],
        warm=False,
    )
    inputs = {
        domain: [{"id": "1", "name": "Harbour Fund"}] for domain in ("aid", "org")
    }
    with Resolver.from_spec(spec, inputs=inputs) as resolver:
        [entity] = resolver.parse("the Harbour Fund paid")
    assert entity.status == "ambiguous"
    assert entity.pack_id == "org"


@pytest.mark.parametrize(
    ("text", "as_of", "found"),
    [
        ("Trade with Serbia and Montenegro", None, ["SRB", "MNE"]),
        ("The State Union of Serbia and Montenegro", "2023-01-01", ["SRB", "MNE"]),
        ("Serbie et Montenegro", None, ["SRB", "MNE"]),
        ("Trade with Serbia and Montenegro", "2004-06-30", ["SCG"]),
        # These names hold one other name at most.
        ("South Yemen and East Germany", None, ["YMD", "DDR"]),
        ("South Yemen and East Germany", "2023-01-01", []),
    ],
)
def test_name_of_an_ended_state_gives_way_to_the_names_it_lists(text, as_of, found):
    with Resolver.auto(warm=False) as resolver:
        parsed = resolver.parse(text, context={"as_of": as_of})
    assert [entity.entity_id for entity in parsed] == [f"country/{c}" for c in found]


def test_name_of_an_ended_record_stays_whole_around_its_other_names() -> None:
    rows = [
        {
            "id": "c1",
            "name": "Kitale Clinic (KC Centre)",
            "other": ["Kitale Clinic", "KC Centre"],
            "end": "2019-01-01",
        },
        {"id": "m1", "name": "Trade Office", "end": "2010-01-01"},
        {"id": "m2", "name": "Labour Office", "end": "2010-01-01"},
        {"id": "m3", "name": "Trade Office and Labour Office", "end": "2020-01-01"},
    ]
    with Resolver.from_records(
        rows, name="name", id="id", aliases="other", valid_until="end", cache=False
    ) as resolver:
        for text, found in {
            "The Kitale Clinic (KC Centre) paid": ["custom/c1"],
            # The two parts ended before the whole did.
            "The Trade Office and Labour Office paid": ["custom/m3"],
        }.items():
            assert [entity.entity_id for entity in resolver.parse(text)] == found
