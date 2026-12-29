"""Tests for dict input shape in bulk()."""

from __future__ import annotations

from unittest.mock import MagicMock

from resolvekit.core.api.bulk import _bulk_dispatch
from resolvekit.core.api.bulk.native import _detect_input_kind
from resolvekit.core.model.bulk_result import BulkResult
from resolvekit.core.model.result import ReasonCode, ResolutionResult, ResolutionStatus
from tests.bulk_stub import mock_resolver as _mock_resolver


def _make_result(
    status: ResolutionStatus = ResolutionStatus.RESOLVED,
    entity_id: str | None = "country/FRA",
    query_text: str | None = None,
) -> ResolutionResult:
    return ResolutionResult(
        status=status,
        entity_id=entity_id,
        reasons=[ReasonCode.EXACT_NAME_MATCH],
        query_text=query_text,
    )


def _make_entity(entity_id: str = "country/FRA", iso3: str = "FRA") -> MagicMock:
    from resolvekit.core.model.entity import CodeRecord, EntityRecord

    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.country",
        canonical_name="France",
        canonical_name_norm="france",
        codes=[
            CodeRecord(system="iso3", value=iso3, value_norm=iso3.lower()),
        ],
    )


def _dispatch(resolver: MagicMock, values: dict, **kwargs) -> object:
    return _bulk_dispatch(
        resolver=resolver,
        values=values,
        to=kwargs.pop("to", None),
        output=kwargs.pop("output", "series"),
        domain=None,
        context=None,
        from_system=None,
        not_found="null",
        on_error="raise",
        on_ambiguous="null",
        **kwargs,
    )


def test_detect_dict():
    kind, vals = _detect_input_kind({"a": "France"})
    assert kind == "dict"
    assert vals == {"a": "France"}


def test_dict_values_resolve_same_keyed():
    fra_entity = _make_entity("country/FRA", "FRA")
    deu_entity = _make_entity("country/DEU", "DEU")

    fra_result = _make_result(entity_id="country/FRA").model_copy(
        update={"entity": fra_entity}
    )
    deu_result = _make_result(entity_id="country/DEU").model_copy(
        update={"entity": deu_entity}
    )
    resolver = _mock_resolver({"France": fra_result, "Germany": deu_result})

    out = _dispatch(resolver, {"a": "France", "b": "Germany"}, to="iso3")

    assert isinstance(out, dict)
    assert set(out.keys()) == {"a", "b"}
    assert out["a"] == "FRA"
    assert out["b"] == "DEU"


def test_dict_repeated_values_dedup():

    france = _make_result(entity_id="country/FRA").model_copy(
        update={"entity": _make_entity("country/FRA", "FRA")}
    )
    resolver = _mock_resolver({"France": france})

    out = _dispatch(resolver, {"a": "France", "b": "France"}, to="iso3")

    assert [call.args[0] for call in resolver._resolve_inner.call_args_list] == [
        "France"
    ]

    assert isinstance(out, dict)
    assert out["a"] == "FRA"
    assert out["b"] == "FRA"


def test_dict_none_value_stays_none():
    resolver = _mock_resolver({})

    out = _dispatch(resolver, {"a": None}, to="iso3")

    assert isinstance(out, dict)
    assert out["a"] is None


def test_dict_to_none_returns_bulkresult():
    """to=None returns a BulkResult with source aligned to dict values in key order."""
    fra_result = _make_result(entity_id="country/FRA", query_text="France")
    deu_result = _make_result(entity_id="country/DEU", query_text="Germany")
    resolver = _mock_resolver({"France": fra_result, "Germany": deu_result})

    out = _dispatch(resolver, {"x": "France", "y": "Germany"}, to=None)

    assert isinstance(out, BulkResult)
    assert out.kind == "dict"
    assert len(out.source) == 2
    assert isinstance(out.values, dict)
    assert set(out.values.keys()) == {"x", "y"}


def test_dict_output_record():
    fra_result = _make_result(entity_id="country/FRA", query_text="France")
    resolver = _mock_resolver({"France": fra_result})

    out = _dispatch(resolver, {"k": "France"}, to=None, output="record")

    assert isinstance(out, BulkResult)
    assert out.kind == "dict"
    assert isinstance(out.values, dict)
    assert "k" in out.values
    record = out.values["k"]
    assert isinstance(record, dict)
    assert record["entity_id"] == "country/FRA"
    assert record["status"] == "resolved"


def test_dict_empty():
    resolver = _mock_resolver({})

    out = _dispatch(resolver, {}, to="iso3")

    assert isinstance(out, dict)
    assert out == {}


def test_dict_empty_to_none_returns_empty_bulkresult():
    resolver = _mock_resolver({})

    out = _dispatch(resolver, {}, to=None)

    assert isinstance(out, BulkResult)
    assert out.kind == "dict"
    assert out.values == {}
    assert len(out.source) == 0


def test_dict_bulkresult_to_list_returns_values_in_key_order():
    fra_result = _make_result(entity_id="country/FRA", query_text="France")
    deu_result = _make_result(entity_id="country/DEU", query_text="Germany")
    resolver = _mock_resolver({"France": fra_result, "Germany": deu_result})

    out = _dispatch(resolver, {"b": "Germany", "a": "France"}, to=None)

    assert isinstance(out, BulkResult)
    assert [r.entity_id for r in out.to_list()] == ["country/DEU", "country/FRA"]


def test_dict_output_frame_returns_list_of_dicts():
    fra_result = _make_result(entity_id="country/FRA", query_text="France")
    resolver = _mock_resolver({"France": fra_result})

    out = _dispatch(resolver, {"k": "France"}, to=None, output="frame")

    assert isinstance(out, BulkResult)
    # A dict has no DataFrame analogue, so values is a list of dicts
    assert isinstance(out.values, list)
    assert out.values[0]["entity_id"] == "country/FRA"
