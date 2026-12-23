"""Selector inference and persistence for rebuild recipes."""

import json
from collections import UserList
from pathlib import Path

import pytest
from pydantic import ValidationError

from resolvekit import ResolverSpec
from resolvekit.capabilities import (
    Capability,
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FullTextSearch,
)


class _CustomMatching(ExactMatching):
    pass


def test_inference_freezes_python_lists_and_preserves_false_and_zero() -> None:
    modules = ["geo.countries", "geo.continents"]
    output = ["iso3", "name"]
    capabilities = [DefaultMatching(), ConfidenceThreshold(0)]
    spec = ResolverSpec(
        module_ids=modules,
        default_to=output,
        capabilities=capabilities,
        warm=False,
        cache_size=0,
    )
    modules.reverse()
    output.clear()
    capabilities.clear()

    assert spec.source == "modules"
    assert spec.module_ids == ("geo.countries", "geo.continents")
    assert spec.default_to == ("iso3", "name")
    assert spec.capabilities == (DefaultMatching(), ConfidenceThreshold(0))
    data = json.loads(spec.model_dump_json())
    assert data["source"] == "modules"
    assert data["default_to"] == ["iso3", "name"]
    assert data["module_ids"] == ["geo.countries", "geo.continents"]
    assert data["warm"] is False
    assert data["cache_size"] == 0
    assert data["capabilities"] == [
        {"type": "default_matching"},
        {"type": "confidence_threshold", "value": 0.0},
    ]
    assert ResolverSpec.model_validate_json(spec.model_dump_json()) == spec
    assert ResolverSpec.model_validate(data) == spec
    assert ResolverSpec.model_validate(spec.model_dump()) == spec
    assert ResolverSpec.model_validate(spec) == spec


@pytest.mark.parametrize(
    "fields",
    [
        {"source": None, "module_ids": ["geo.countries"]},
        {"datapack_paths": "path"},
        {"datapack_paths": [Path("  ")]},
        {"module_ids": []},
        {"module_ids": (" ",)},
        {"module_ids": frozenset(["geo.countries"])},
        {"module_ids": iter(["geo.countries"])},
        {"module_ids": ["geo.countries"], "datapack_paths": ["path"]},
        {"source": "auto", "capabilities": None},
        {"source": "auto", "capabilities": []},
        {"source": "auto", "capabilities": [Capability()]},
        {"source": "auto", "capabilities": {ExactMatching()}},
        {"source": "auto", "capabilities": iter([ExactMatching()])},
        {"source": "auto", "capabilities": [_CustomMatching()]},
        {"source": "auto", "capabilities": [ForDomain("geo", [_CustomMatching()])]},
        {"source": "auto", "capabilities": [ForDomain("geo", [])]},
        {
            "source": "auto",
            "capabilities": [ForDomain("geo", [ForDomain("geo", [ExactMatching()])])],
        },
    ],
)
def test_invalid_python_selections(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ResolverSpec.model_validate(fields)


def test_selectors_maintain_explicit_lite_and_infer_paths() -> None:
    spec = ResolverSpec(source="lite", module_ids=["geo.countries"])
    assert spec.source == "lite"
    assert ResolverSpec.model_validate_json(spec.model_dump_json()).source == "lite"
    paths = [Path("one"), Path("two")]
    assert ResolverSpec(datapack_paths=paths).source == "datapacks"


def test_finite_capability_sequence_is_supported() -> None:
    capabilities = UserList([ExactMatching(), FullTextSearch()])
    spec = ResolverSpec(module_ids=["geo.countries"], capabilities=capabilities)
    capabilities.clear()
    assert spec.capabilities == (ExactMatching(), FullTextSearch())


def test_wire_mapping_needs_a_source_only_as_json() -> None:
    payload = {
        "module_ids": ["geo.countries"],
        "capabilities": [{"type": "exact_matching"}],
    }
    spec = ResolverSpec.model_validate(payload)
    assert spec.source == "modules"
    assert spec.capabilities == (ExactMatching(),)
    with pytest.raises(ValidationError, match="source"):
        ResolverSpec.model_validate_json(json.dumps(payload))
    payload["source"] = "modules"
    assert ResolverSpec.model_validate_json(json.dumps(payload)) == spec


@pytest.mark.parametrize(
    "options", [{}, {"exclude_unset": True}, {"exclude_defaults": True}]
)
def test_every_dump_records_the_version_and_types(options: dict[str, bool]) -> None:
    spec = ResolverSpec(
        source="auto",
        capabilities=[ExactMatching(), ForDomain("geo", [ConfidenceThreshold(0)])],
        warm=False,
    )
    assert spec.model_dump(**options)["version"] == 1
    payload = spec.model_dump_json(**options)
    assert json.loads(payload)["version"] == 1
    assert ResolverSpec.model_validate_json(payload) == spec
    assert "version" not in spec.model_dump(exclude={"version"}, **options)
    assert spec.model_dump(include={"source"}, **options) == {"source": "auto"}


@pytest.mark.parametrize(
    "payload",
    [
        '{"module_ids":["geo.countries"]}',
        '{"version":1,"module_ids":["geo.countries"]}',
        '{"version":2,"source":"auto"}',
        '{"version":1,"source":"auto","capabilities":[{"type":"unknown"}]}',
        '{"version":1,"source":"auto","capabilities":[{"type":"confidence_threshold","value":NaN}]}',
        '{"version":1,"source":"auto","capabilities":null}',
        '{"version":1,"source":"auto","capabilities":[]}',
    ],
)
def test_json_requires_explicit_known_tags(payload: str) -> None:
    with pytest.raises(ValidationError):
        ResolverSpec.model_validate_json(payload)


def test_schema_describes_required_selection_and_capability_tags() -> None:
    schema = ResolverSpec.model_json_schema()
    assert schema["required"] == ["source"]
    assert schema["properties"]["version"]["const"] == 1
    assert "confidence_threshold" not in schema["properties"]
    assert "module_ids" in schema["oneOf"][2]["required"]
    assert "exact_matching" in json.dumps(schema["properties"]["capabilities"])
    assert schema["properties"]["capabilities"]["type"] == "array"
    assert schema["properties"]["capabilities"]["minItems"] == 1
    assert schema["$defs"]["ConfidenceThreshold"]["required"] == ["type", "value"]
    assert r"\S" in repr(schema["properties"]["datapack_paths"])
