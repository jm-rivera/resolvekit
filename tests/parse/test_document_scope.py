"""Public parse decisions must be independent of display, batching and hit order."""

from unittest.mock import patch

import pytest

from resolvekit import Resolver
from resolvekit.capabilities import FuzzyMatching
from resolvekit.core.model import ReasonCode
from resolvekit.specs import Column

pytest.importorskip("ahocorasick_rs")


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
            assert [hit.surface for hit in scoped.entities] == ["Amber Field"]
            assert scoped.entities[0].resolution.entity_id == "custom/0"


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
            resolver.store_for("custom"),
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
        with pytest.warns(DeprecationWarning, match="dict"):
            resolver.parse_bulk(values={"Amber Field": "Alps Xavier"})


@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), -1, True])
def test_invalid_budgets(timeout):
    with documents() as resolver:
        with pytest.raises(ValueError, match="timeout"):
            resolver.parse("Amber Field", timeout=timeout)
        with pytest.raises(ValueError, match="timeout"):
            resolver.suggest("Amber", timeout=timeout)


@pytest.mark.parametrize("routing_mode", ["auto", "hybrid", "explicit"])
def test_detector_pins_link_output_and_replay(routing_mode):
    from pathlib import Path

    from resolvekit.specs import EntityType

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
            routing_mode=routing_mode,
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
                resolver.store_for("custom"),
                "entity_types_by_id",
                side_effect=OSError("offline"),
            ):
                result = resolver.parse("France")
                assert [hit.pack_id for hit in result.entities] == ["geo"]
                assert result._pack_failures == (("custom", (ReasonCode.STORE_ERROR,)),)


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
            resolver, "_resolve_inner", wraps=resolver._resolve_inner
        ) as observe,
    ):
        resolver.parse_bulk(values=["Amber Field", "Alps Xavier"], timeout=10)
        assert len(observe.call_args_list) == 2
        a, b = observe.call_args_list
        assert a.kwargs["deadline"] is not None
        assert a.kwargs["deadline"] == b.kwargs["deadline"]
