"""Validation and persistence of the selections in a recipe."""

import json
from collections import UserList
from pathlib import Path

import pytest
from pydantic import ValidationError

from resolvekit import ResolverSpec
from resolvekit.capabilities import (
    Capability,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FullTextSearch,
    PreferTypes,
)
from resolvekit.specs import Modules, Overlay


class _CustomMatching(ExactMatching):
    pass


def test_recipe_freezes_python_lists_and_preserves_false_and_zero() -> None:
    modules = ["geo.countries", "geo.continents"]
    capabilities = [DefaultMatching(), PreferTypes("geo.country")]
    spec = ResolverSpec(
        sources=[Modules(modules)],
        capabilities=capabilities,
        warm=False,
        cache_size=0,
    )
    modules.reverse()
    capabilities.clear()

    assert spec.sources == (Modules(["geo.countries", "geo.continents"]),)
    assert spec.capabilities == (DefaultMatching(), PreferTypes("geo.country"))
    data = json.loads(spec.model_dump_json())
    assert data["sources"] == [
        {"type": "modules", "ids": ["geo.countries", "geo.continents"]}
    ]
    assert data["warm"] is False
    assert data["cache_size"] == 0
    assert data["capabilities"] == [
        {"type": "default_matching"},
        {"type": "prefer_types", "types": ["geo.country"]},
    ]
    assert ResolverSpec.model_validate_json(spec.model_dump_json()) == spec
    assert ResolverSpec.model_validate(data) == spec
    assert ResolverSpec.model_validate(spec.model_dump()) == spec
    assert ResolverSpec.model_validate(spec) == spec


@pytest.mark.parametrize(
    "fields",
    [
        {"sources": None},
        {"sources": {"type": "modules"}},
        {"sources": iter([Modules()])},
        {"sources": [{"type": "datapacks", "paths": "path"}]},
        {"sources": [{"type": "datapacks", "paths": [Path("  ")]}]},
        {"sources": [{"type": "modules", "ids": (" ",)}]},
        {"sources": [{"type": "modules", "ids": frozenset(["geo.countries"])}]},
        {"sources": [{"type": "modules", "ids": iter(["geo.countries"])}]},
        {"sources": [Overlay("rows", link_on=["name"])]},
        {"sources": [{"type": "modules"}], "capabilities": None},
        {"sources": [{"type": "modules"}], "capabilities": []},
        {"sources": [{"type": "modules"}], "capabilities": [Capability()]},
        {"sources": [{"type": "modules"}], "capabilities": {ExactMatching()}},
        {"sources": [{"type": "modules"}], "capabilities": iter([ExactMatching()])},
        {"sources": [{"type": "modules"}], "capabilities": [_CustomMatching()]},
        {
            "sources": [{"type": "modules"}],
            "capabilities": [ForDomain("geo", [_CustomMatching()])],
        },
        {"sources": [{"type": "modules"}], "capabilities": [ForDomain("geo", [])]},
        {
            "sources": [{"type": "modules"}],
            "capabilities": [ForDomain("geo", [ForDomain("geo", [ExactMatching()])])],
        },
    ],
)
def test_invalid_python_selections(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ResolverSpec.model_validate(fields)


def test_finite_capability_sequence_is_supported() -> None:
    capabilities = UserList([ExactMatching(), FullTextSearch()])
    spec = ResolverSpec(sources=[Modules(["geo.countries"])], capabilities=capabilities)
    capabilities.clear()
    assert spec.capabilities == (ExactMatching(), FullTextSearch())


@pytest.mark.parametrize(
    "options", [{}, {"exclude_unset": True}, {"exclude_defaults": True}]
)
def test_every_dump_records_the_version_and_types(options: dict[str, bool]) -> None:
    spec = ResolverSpec(
        sources=[Modules()],
        capabilities=[ExactMatching(), ForDomain("geo", [PreferTypes("geo.country")])],
        warm=False,
    )
    assert spec.model_dump(**options)["version"] == 1
    payload = spec.model_dump_json(**options)
    assert json.loads(payload)["version"] == 1
    assert ResolverSpec.model_validate_json(payload) == spec
    assert "version" not in spec.model_dump(exclude={"version"}, **options)
    assert json.loads(payload)["sources"][0]["type"] == "modules"
    assert spec.model_dump(include={"trace"}) == {"trace": False}


@pytest.mark.parametrize(
    "payload",
    [
        '{"sources":[{"ids":["geo.countries"]}]}',
        '{"sources":[{"type":"modules","ids":"geo.countries"}]}',
        '{"version":2,"sources":[{"type":"modules"}]}',
        '{"sources":[{"type":"records","input":"a","name":"n","entity_type":{"type":"column"}}]}',
        '{"sources":[{"type":"records","input":"a","name":"n","entity_type":{"type":"literal"}}]}',
        '{"sources":[{"type":"modules"}],"overlays":[{"link_on":["name"]}]}',
        '{"version":1,"sources":[{"type":"modules"}],"capabilities":[{"type":"unknown"}]}',
        '{"version":1,"sources":[{"type":"modules"}],"capabilities":[{"type":"matcher","name":"m","evidence":"inexact","accept_from":NaN}]}',
        '{"version":1,"sources":[{"type":"modules"}],"capabilities":null}',
        '{"version":1,"sources":[{"type":"modules"}],"capabilities":[]}',
    ],
)
def test_json_requires_known_tags_and_every_required_field(payload: str) -> None:
    with pytest.raises(ValidationError):
        ResolverSpec.model_validate_json(payload)


def test_schema_describes_required_selection_and_capability_tags() -> None:
    schema = ResolverSpec.model_json_schema()
    assert schema["required"] == ["sources"]
    assert schema["properties"]["version"]["const"] == 1
    for kind in ("Modules", "Datapacks", "RecordSource"):
        assert "type" in schema["$defs"][kind]["required"]
    assert "exact_matching" in json.dumps(schema["properties"]["capabilities"])
    assert schema["properties"]["capabilities"]["type"] == "array"
    assert schema["properties"]["capabilities"]["minItems"] == 1
    assert schema["$defs"]["PreferTypes"]["required"] == ["type", "types"]
    assert r"\S" in repr(schema["$defs"]["Datapacks"]["properties"]["paths"])
