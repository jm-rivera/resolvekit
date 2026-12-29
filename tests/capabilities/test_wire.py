"""The JSON form of a capability selection and its schema."""

import json

import pytest
from pydantic import ValidationError

from resolvekit import ResolverSpec
from resolvekit.capabilities import (
    DefaultMatching,
    ExactMatching,
    ForDomain,
    PreferTypes,
)
from resolvekit.specs import Modules

_EXACT = {"type": "exact_matching"}
_SCOPE = {"type": "for_domain", "domain": "custom", "capabilities": [_EXACT]}
_PREFER = {"type": "prefer_types"}
_OWN = {
    "type": "custom",
    "name": "Register",
    "version": None,
    "batch_size": 256,
    "hint_keys": [],
    "overrides_stored": False,
    "settings": {},
}


@pytest.mark.parametrize(
    ("declaration", "valid"),
    [
        (_SCOPE, True),
        (_SCOPE | {"capabilities": [_SCOPE]}, False),
        (_SCOPE | {"capabilities": []}, False),
        # Python counts this control character as blank, but Pydantic's regex does not.
        (_SCOPE | {"domain": "\x1c"}, False),
        (_SCOPE | {"capabilities": [{"type": "unknown"}]}, False),
        ({"type": "unknown"}, False),
        ({"value": 0.5}, False),
        (_EXACT | {"version": 1}, False),
        (_EXACT | {"version": True}, False),
        (_EXACT | {"factory": "os"}, False),
        (_PREFER | {"types": ["org.a", "org.b"]}, True),
        (_SCOPE | {"capabilities": [_PREFER | {"types": ["org.a"]}]}, True),
        (_PREFER, False),
        (_PREFER | {"types": "org.a"}, False),
        (_PREFER | {"types": []}, False),
        (_PREFER | {"types": [" "]}, False),
        (_PREFER | {"types": [1]}, False),
        (_OWN, True),
        (_OWN | {"settings": {"path": "a.csv", "words": [1, None]}}, True),
        (_OWN | {"batch_size": 8, "version": "1", "overrides_stored": True}, True),
        (_OWN | {"hint_keys": ["country", "year"]}, True),
        (_SCOPE | {"capabilities": [_OWN]}, True),
        (_OWN | {"name": " "}, False),
        (_OWN | {"version": ""}, False),
        (_OWN | {"batch_size": 0}, False),
        (_OWN | {"batch_size": True}, False),
        (_OWN | {"hint_keys": [" "]}, False),
        (_OWN | {"hint_keys": "year"}, False),
        (_OWN | {"overrides_stored": 1}, False),
        (_OWN | {"settings": []}, False),
        (_OWN | {"module": "os"}, False),
    ],
)
def test_capability_schema_matches_validation(declaration, valid):
    payload = {
        "version": 1,
        "sources": [{"type": "modules"}],
        "capabilities": [_EXACT, declaration],
    }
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


def test_json_preserves_symbolic_default_scopes():
    selection = (DefaultMatching(), ForDomain("org", [PreferTypes("org.a")]))
    spec = ResolverSpec(sources=[Modules()], capabilities=selection)
    assert spec.model_dump(mode="json")["capabilities"] == [
        {"type": "default_matching"},
        {
            "type": "for_domain",
            "domain": "org",
            "capabilities": [{"type": "prefer_types", "types": ["org.a"]}],
        },
    ]
    restored = ResolverSpec.model_validate_json(spec.model_dump_json())
    assert restored.capabilities == selection


def test_python_wire_tuples_follow_the_same_ordered_sequence_rules():
    scoped = _SCOPE | {"capabilities": (_EXACT,)}
    spec = ResolverSpec.model_validate(
        {"version": 1, "sources": [{"type": "modules"}], "capabilities": (scoped,)}
    )
    assert spec.capabilities == (ForDomain("custom", [ExactMatching()]),)
