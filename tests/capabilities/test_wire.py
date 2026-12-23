"""The JSON form of a capability selection and its schema."""

import json

import pytest
from pydantic import ValidationError

from resolvekit import ResolverSpec
from resolvekit.capabilities import (
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
)

_EXACT = {"type": "exact_matching"}
_SCOPE = {"type": "for_domain", "domain": "custom", "capabilities": [_EXACT]}
_THRESHOLD = {"type": "confidence_threshold"}
_PREFER = {"type": "prefer_types"}


@pytest.mark.parametrize(
    ("declaration", "valid"),
    [
        (_SCOPE, True),
        (_THRESHOLD | {"value": 0.5}, True),
        (_SCOPE | {"capabilities": [_SCOPE]}, False),
        (_SCOPE | {"capabilities": []}, False),
        # Python counts this control character as blank, but Pydantic's regex does not.
        (_SCOPE | {"domain": "\x1c"}, False),
        (_SCOPE | {"capabilities": [{"type": "unknown"}]}, False),
        ({"type": "unknown"}, False),
        ({"value": 0.5}, False),
        (_EXACT | {"version": 2}, False),
        (_EXACT | {"version": True}, False),
        (_EXACT | {"factory": "os"}, False),
        (_THRESHOLD | {"value": False}, False),
        (_THRESHOLD | {"value": True}, False),
        (_THRESHOLD | {"value": "0.5"}, False),
        (_THRESHOLD | {"value": 1.5}, False),
        (_PREFER | {"types": ["org.a", "org.b"]}, True),
        (_SCOPE | {"capabilities": [_PREFER | {"types": ["org.a"]}]}, True),
        (_PREFER, False),
        (_PREFER | {"types": "org.a"}, False),
        (_PREFER | {"types": []}, False),
        (_PREFER | {"types": [" "]}, False),
        (_PREFER | {"types": [1]}, False),
    ],
)
def test_capability_schema_matches_validation(declaration, valid):
    payload = {"version": 1, "source": "auto", "capabilities": [_EXACT, declaration]}
    if valid:
        spec = ResolverSpec.model_validate_json(json.dumps(payload))
        assert spec.model_dump(mode="json")["capabilities"] == [_EXACT, declaration]
    else:
        for validate in (
            lambda: ResolverSpec.model_validate_json(json.dumps(payload)),
            lambda: ResolverSpec.model_validate(payload),
        ):
            with pytest.raises(ValidationError) as caught:
                validate()
            assert caught.value.errors()[0]["loc"][:2] == ("capabilities", 1)
    validator = pytest.importorskip("jsonschema").Draft202012Validator
    for mode in ("validation", "serialization"):
        assert (
            validator(ResolverSpec.model_json_schema(mode=mode)).is_valid(payload)
            == valid
        )


def test_a_recipe_with_a_version_in_each_declaration_loads():
    nested = _SCOPE | {"version": 1, "capabilities": [_EXACT | {"version": 1}]}
    payload = {"version": 1, "source": "auto", "capabilities": [nested]}
    spec = ResolverSpec.model_validate_json(json.dumps(payload))
    saved = spec.model_dump(mode="json")["capabilities"]
    assert saved == [_SCOPE | {"capabilities": [_EXACT]}]


def test_json_preserves_symbolic_default_scopes_and_zero():
    selection = (DefaultMatching(), ForDomain("org", [ConfidenceThreshold(0)]))
    spec = ResolverSpec(source="auto", capabilities=selection)
    assert spec.model_dump(mode="json")["capabilities"] == [
        {"type": "default_matching"},
        {
            "type": "for_domain",
            "domain": "org",
            "capabilities": [{"type": "confidence_threshold", "value": 0.0}],
        },
    ]
    restored = ResolverSpec.model_validate_json(spec.model_dump_json())
    assert restored.capabilities == selection


def test_python_wire_tuples_follow_the_same_ordered_sequence_rules():
    scoped = _SCOPE | {"capabilities": (_EXACT,)}
    spec = ResolverSpec.model_validate(
        {"version": 1, "source": "auto", "capabilities": (scoped,)}
    )
    assert spec.capabilities == (ForDomain("custom", [ExactMatching()]),)
