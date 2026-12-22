"""Parity of the capability schema and spec/bundle decoding."""

import json

import pytest
from pydantic import ValidationError

from resolvekit import ResolverSpec
from resolvekit.capabilities import (
    CompositeCapability,
    ExactMatching,
    ForDomain,
    SourceCapability,
)
from resolvekit.capabilities._wire import decode_capabilities

_SOURCE = {
    "type": "source",
    "version": 1,
    "id": "warehouse.reg",
    "source_version": "v1",
    "domain": "custom",
    "provides": "exact_code",
    "requires_code_system": "reg",
    "implementation": "rev 2",
    "parameters": {"options": [True, None, 2]},
}
_EXACT = {"type": "exact_matching", "version": 1}
_SCOPE = {
    "type": "for_domain",
    "version": 1,
    "domain": "custom",
    "capabilities": [_EXACT],
}


@pytest.mark.parametrize(
    ("declaration", "valid"),
    [
        (_SOURCE, True),
        (_SOURCE | {"implementation": None}, True),
        (_SOURCE | {"implementation": ""}, False),
        (_SOURCE | {"implementation": "rev 2\n"}, False),
        (_SOURCE | {"id": "warehouse.reg\n"}, False),
        (_SOURCE | {"implementation": " rev 2"}, False),
        (_SOURCE | {"source_version": "v1 "}, False),
        (_SOURCE | {"requires_code_system": "reg "}, False),
        (_SOURCE | {"domain": " custom"}, False),
        (_SOURCE | {"parameters": None}, False),
        (_SOURCE | {"factory": "example"}, False),
        (_SCOPE, True),
        (_SCOPE | {"capabilities": [_SOURCE]}, True),
        (_SCOPE | {"capabilities": [_SCOPE]}, False),
        (_SCOPE | {"capabilities": []}, False),
        (_EXACT | {"version": True}, False),
        ({"type": "confidence_threshold", "version": 1, "value": False}, False),
    ],
)
def test_capability_schema_matches_both_decoders(declaration, valid):
    payload = {"version": 1, "source": "auto", "capabilities": [declaration]}
    if valid:
        spec = ResolverSpec.model_validate_json(json.dumps(payload))
        assert spec.capabilities == decode_capabilities([declaration])
        assert spec.model_dump(mode="json")["capabilities"] == [declaration]
    else:
        with pytest.raises(ValidationError):
            ResolverSpec.model_validate_json(json.dumps(payload))
        with pytest.raises(ValueError, match=r"capabilities\[0\]"):
            decode_capabilities([declaration])
    validator = pytest.importorskip("jsonschema").Draft202012Validator
    for mode in ("validation", "serialization"):
        assert (
            validator(ResolverSpec.model_json_schema(mode=mode)).is_valid(payload)
            == valid
        )


def test_python_wire_tuples_follow_the_same_ordered_sequence_rules():
    scoped = _SCOPE | {"capabilities": (_EXACT,)}
    spec = ResolverSpec.model_validate(
        {"version": 1, "source": "auto", "capabilities": (scoped,)}
    )
    assert spec.capabilities == (ForDomain("custom", [ExactMatching()]),)


def test_python_and_serialized_sources_share_field_constraints():
    with pytest.raises(ValueError, match="implementation"):
        SourceCapability(
            id="warehouse.reg",
            version="v1",
            domain="custom",
            provides="exact_code",
            requires_code_system="reg",
            implementation=" rev 2",
            factory=lambda: None,
        )


def test_non_json_parameter_in_a_source_reports_its_declaration():
    with pytest.raises(ValueError, match=r"capabilities\[1\].*finite JSON"):
        decode_capabilities([_EXACT, _SOURCE | {"parameters": {"x": float("inf")}}])


def test_serialization_and_revalidation_reuse_a_frozen_composite():
    calls = []

    class CompanyMatching(CompositeCapability):
        def expand(self):
            calls.append(self)
            return (ExactMatching(),)

    match = CompanyMatching()
    spec = ResolverSpec(source="auto", capabilities=[ForDomain("custom", [match])])
    revalidated = ResolverSpec.model_validate(spec)
    assert revalidated.capabilities is spec.capabilities
    assert revalidated.model_dump(mode="json")["capabilities"] == [_SCOPE]
    assert calls == [match]
