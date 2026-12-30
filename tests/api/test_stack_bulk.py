import csv

import pytest

from resolvekit import Resolver
from resolvekit._core.model import ReasonCode, ResolutionResult, ResolutionStatus
from resolvekit.capabilities import Corrections, Reject


def test_a_rejected_text_is_explained_but_not_queued_for_review(tmp_path):
    corrections = Corrections({"Ignore this": Reject("a heading")})
    with Resolver.auto(warm=False, capabilities=[corrections]) as resolver:
        bulk = resolver.bulk(
            values=["Ignore this", "zzzzzzzzzzzzzzzz"],
            to=None,
        )
        assert "a heading" in bulk.explain()[0].as_text()
        review = tmp_path / "review.csv"
        bulk.to_review(review)
        with review.open(newline="", encoding="utf-8-sig") as stream:
            assert [row["value"] for row in csv.DictReader(stream)] == [
                "zzzzzzzzzzzzzzzz"
            ]


def test_bulk_fixed_country_name_context_obeys_each_row_deadline():
    with Resolver.auto(warm=False, default_timeout=1e-12) as resolver:
        bulk = resolver.bulk(
            values=["France", None, "Italy"],
            context={"country": "Canada"},
            to=None,
            on_error="null",
        )
        assert bulk.values == [None, None, None]
        assert [(row.status, row.reasons) for row in bulk.source] == [
            (ResolutionStatus.ERROR, (ReasonCode.TIMEOUT,)),
            (ResolutionStatus.NO_MATCH, (ReasonCode.INVALID_QUERY,)),
            (ResolutionStatus.ERROR, (ReasonCode.TIMEOUT,)),
        ]
        with pytest.raises(ValueError, match="entity_types"):
            resolver.bulk(
                values=[],
                context={"country": "Canada", "entity_types": "invalid"},
                to=None,
                on_error="null",
            )


def test_bulk_retries_timed_out_country_name_before_reusing_context(monkeypatch):
    with Resolver.auto(warm=False, default_timeout=10.0) as resolver:
        original_resolve = resolver._resolve_flow.resolve_label
        country_lookups = []

        def resolve_country(text, **kwargs):
            country_lookups.append(text)
            if len(country_lookups) == 1:
                return ResolutionResult(
                    status=ResolutionStatus.ERROR, reasons=(ReasonCode.TIMEOUT,)
                )
            return original_resolve(text, **kwargs)

        monkeypatch.setattr(resolver._resolve_flow, "resolve_label", resolve_country)
        bulk = resolver.bulk(
            values=["Canada", "Canada", "Canada"],
            context={"country": "Canada", "entity_types": {"geo.country"}},
            to=None,
            on_error="null",
        )
        assert country_lookups == ["Canada", "Canada"]
        assert bulk.source[0].reasons == (ReasonCode.TIMEOUT,)
        assert bulk.source[1] is bulk.source[2]
        assert bulk.source[1].status is not ResolutionStatus.ERROR
        assert bulk.source[1]._resolve_context.country == "CA"


@pytest.mark.parametrize(
    ("metrics", "dtype"),
    [
        ((0, "unknown", 1.5), "Object"),
        ((1, 10**100, -1), "Object"),
        ((1, 2.5, 3), "Object"),
        ((1, True, 3), "Object"),
        ((1, None, 3), "Int64"),
        ((1.5, None, 2.0), "Float64"),
        ((True, None, False), "Boolean"),
        (("a", None, "b"), "String"),
    ],
)
def test_polars_bulk_preserves_attribute_types(metrics, dtype):
    pl = pytest.importorskip("polars")
    with Resolver.from_records(
        [
            {"name": "Copper Finch", "metric": metrics[0]},
            {"name": "Indigo Wren", "metric": metrics[1]},
            {"name": "Scarlet Tanager", "metric": metrics[2]},
        ],
        name="name",
        attrs=["metric"],
        cache=False,
        warm=False,
    ) as resolver:
        column = resolver.bulk(
            values=pl.Series(
                "birds", ["Copper Finch", "Indigo Wren", "Scarlet Tanager"]
            ),
            to="metric",
            on_no_value="null",
        )
    assert column.name == "birds"
    assert column.dtype == getattr(pl, dtype)
    values = column.to_list()
    assert values == list(metrics)
    assert [type(value) for value in values] == [type(value) for value in metrics]
