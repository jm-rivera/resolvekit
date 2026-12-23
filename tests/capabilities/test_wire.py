"""Parity of the capability schema and spec/bundle decoding."""

import json

import pytest
from pydantic import ValidationError

from resolvekit import ResolverSpec
from resolvekit.capabilities import ExactMatching, ForDomain
from resolvekit.capabilities._wire import decode_capabilities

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
        (_SCOPE, True),
        (_SCOPE | {"capabilities": [_SCOPE]}, False),
        (_SCOPE | {"capabilities": []}, False),
        # Python counts this control character as blank, but Pydantic's regex does not.
        (_SCOPE | {"domain": "\x1c"}, False),
        (_SCOPE | {"capabilities": [{"type": "unknown", "version": 1}]}, False),
        ({"type": "unknown", "version": 1}, False),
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
