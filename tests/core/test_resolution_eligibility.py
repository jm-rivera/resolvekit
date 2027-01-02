"""Filters count only the records that they admit, however many others match."""

from datetime import date
from pathlib import Path

import pytest

from resolvekit import Resolver
from resolvekit._core.model import (
    EntityRecord,
    ReasonCode,
    ResolutionContext,
    ResolutionStatus,
)
from resolvekit._core.util.normalization import NormalizationProfile, TextNormalizer
from resolvekit.specs import Column
from tests.conftest import MockEntityStore, make_query, single_pack_runner


def _records(rows, domain="geo", **columns):
    return Resolver.from_records(
        rows,
        domain=domain,
        id="id",
        name="name",
        entity_type=Column("kind"),
        cache=False,
        warm=False,
        **columns,
    )


@pytest.fixture(scope="module")
def many():
    """One subregion among 300 countries of its name, which ended in 1990."""
    rows = [
        {
            "id": f"c{i:03}",
            "name": "Test place",
            "kind": "geo.country",
            "end": "1990-01-01",
        }
        for i in range(300)
    ]
    rows.append({"id": "right", "name": "Test place", "kind": "geo.subregion"})
    with _records(rows, valid_until="end") as resolver:
        yield resolver


@pytest.mark.parametrize("text", ["Test place", "Test plcae"])
@pytest.mark.parametrize(
    "context", [{"entity_types": ["geo.subregion"]}, {"as_of": date(2000, 1, 1)}]
)
def test_a_filter_finds_the_record_that_it_admits_among_many(many, text, context):
    assert many.resolve_id(text, context=context) == "geo/right"


def test_many_owners_of_a_name_are_ambiguous(many):
    result = many.resolve("Test place", context={"entity_types": ["geo.country"]})
    assert result.reasons == (ReasonCode.AMBIGUOUS_MULTIPLE_EXACT,)


@pytest.mark.parametrize("text", ["Springfield", "Springfeld"])
@pytest.mark.parametrize(
    ("prominences", "expected"),
    [
        ([0.1] * 24 + [0.95], "geo/24"),
        ([0.1] * 23 + [0.95, 0.95], None),
        ([0.95] * 25, None),
    ],
    ids=["clear-leader", "two-tied-leaders", "all-tied"],
)
def test_only_a_clear_leader_wins_among_many_cities(text, prominences, expected):
    store = MockEntityStore(
        entities={
            f"geo/{i}": EntityRecord(
                entity_id=f"geo/{i}",
                entity_type="geo.city",
                canonical_name="Springfield",
                canonical_name_norm="springfield",
                prominence=prominence,
            )
            for i, prominence in enumerate(prominences)
        }
    )
    result = single_pack_runner(store=store, pack_id="geo").resolve(
        make_query(text),
        ResolutionContext(),
    )
    assert result.entity_id == expected
    assert result.is_ambiguous == (expected is None)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("Amber Trail", "custom/partial"), ("Harbr Lights", "custom/whole")],
)
def test_names_of_another_type_do_not_crowd_out_a_weaker_match(text, expected):
    rows = [
        {"id": f"{kind}{i}", "name": f"{kind} {i:03}", "kind": "custom.bad"}
        for kind in ("Amber Trail", "Harbor Lights Company")
        for i in range(600)
    ]
    rows += [
        {"id": "partial", "name": "Amber Trail East", "kind": "custom.good"},
        {"id": "whole", "name": "Harbor Lights", "kind": "custom.good"},
    ]
    with _records(rows, domain="custom") as resolver:
        assert (
            resolver.resolve_id(text, context={"entity_types": ["custom.good"]})
            == expected
        )


def test_a_record_that_a_filter_leaves_out_is_no_answer():
    directory = Path(__file__).parents[2] / "src/resolvekit/_data/geo"
    with Resolver.from_datapacks(
        datapack_paths=[
            directory / name for name in ("countries", "regions", "continents")
        ],
        warm=False,
    ) as resolver:
        near = resolver.resolve(
            "Australia", context={"entity_types": ["geo.subregion"]}
        )
        assert near.reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)
        assert near.candidates[0].entity_id == "country/AUS"
        miss = resolver.resolve("Frnace", context={"country": "DE"})
        assert miss.status == ResolutionStatus.NO_MATCH


def test_explained_uses_actual_pack_query_and_custom_transform(geo_test_datapack):
    class AliasNormalizer(TextNormalizer):
        def normalize(self, text):
            if text == "private-name":
                return "United States"
            if text == "us":
                return "irrelevant"
            return super().normalize(text)

    with Resolver.from_datapacks(
        datapack_paths=[geo_test_datapack], normalizer=AliasNormalizer(), warm=False
    ) as resolver:
        card = resolver.resolve("private-name").explain()
        assert card.entity_id == "country/USA"
        assert card.query_text == "private-name"
        assert card.normalized_text == "united states"
        assert resolver.resolve_id("us", from_system="iso2") == "country/USA"


def test_scorecard_reports_pack_normalization_and_skips_empty_forms(geo_test_datapack):
    with Resolver.from_datapacks(
        datapack_paths=[geo_test_datapack], warm=False
    ) as resolver:
        card = resolver.resolve("**United States**").explain()
        assert card.entity_id == "country/USA"
        assert card.normalized_text == "united states"

        resolver._pack_normalizers["geo"] = TextNormalizer(
            NormalizationProfile(strip_punctuation=True)
        )
        no_match = resolver.resolve(".").explain()
        assert no_match.status == ResolutionStatus.NO_MATCH
        assert tuple(no_match.reasons) == (ReasonCode.NO_CANDIDATES,)
        assert not no_match.normalized_text


@pytest.fixture(scope="module")
def bundled():
    with Resolver.auto(warm=False) as resolver:
        yield resolver


@pytest.mark.parametrize(
    ("text", "context", "expected"),
    [
        # Geo reads this as an ambiguous region, with less score.
        ("East African Community", None, "EastAfricanCommunity"),
        # Geo's scoped full-text and fuzzy lookups are cut off for these.
        ("JSF", {"country": "US"}, "org/oecd:agency:915:5"),
        ("AFD", {"country": "US"}, "org/oecd:agency:FRA:3"),
    ],
)
def test_bundled_match_is_not_lost_to_another_pack(bundled, text, context, expected):
    assert bundled.resolve_id(text, context=context) == expected


@pytest.mark.parametrize("code", ["GBR", "DNK", "BHR", "USA"])
def test_country_code_out_of_scope_is_not_matched_to_an_org(bundled, code):
    result = bundled.resolve(code, context={"country": "KE"})
    assert result.status is ResolutionStatus.NO_MATCH
    assert result.pack_id == "geo"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Not a country code, so the fuzzy match to the org stands.
        ("KFW", "org/oecd:agency:DEU:2"),
        # The code of the Central African Republic, and the exact name of an org.
        ("CAF", "org/oecd:provider:1015"),
    ],
)
def test_org_match_survives_country_scope(bundled, text, expected):
    assert bundled.resolve_id(text, context={"country": "KE"}) == expected
