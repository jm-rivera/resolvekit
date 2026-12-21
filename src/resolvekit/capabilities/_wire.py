"""Versioned JSON forms for capability recipes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from resolvekit.capabilities._declarations import (
    Capability,
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FullTextSearch,
    FuzzyMatching,
)

_MATCHERS = {
    "default_matching": DefaultMatching,
    "exact_matching": ExactMatching,
    "full_text_search": FullTextSearch,
    "fuzzy_matching": FuzzyMatching,
}
_MATCHER_TAGS: dict[type[Capability], str] = {
    cls: tag for tag, cls in _MATCHERS.items()
}
_WIRE_VERSION = 1


def encode_capabilities(
    capabilities: tuple[Capability, ...],
) -> list[dict[str, object]]:
    """Encode a recipe, preserving ordered declarations and symbolic defaults."""
    return [
        _encode(declaration, f"capabilities[{index}]")
        for index, declaration in enumerate(capabilities)
    ]


def _encode(
    declaration: Capability, path: str, *, scoped: bool = False
) -> dict[str, object]:
    cls = type(declaration)
    if cls in _MATCHER_TAGS:
        return {"type": _MATCHER_TAGS[cls], "version": _WIRE_VERSION}
    if type(declaration) is ConfidenceThreshold:
        return {
            "type": "confidence_threshold",
            "version": _WIRE_VERSION,
            "value": declaration.value,
        }
    if type(declaration) is ForDomain:
        if scoped:
            raise ValueError(f"Nested domain scope at {path}")
        if not declaration.capabilities:
            raise ValueError(f"Empty domain scope at {path}")
        return {
            "type": "for_domain",
            "version": _WIRE_VERSION,
            "domain": declaration.domain,
            "capabilities": [
                _encode(child, f"{path}.capabilities[{index}]", scoped=True)
                for index, child in enumerate(declaration.capabilities)
            ],
        }
    raise TypeError(f"Unsupported capability {cls.__name__} at {path}")


def decode_capabilities(value: object) -> tuple[Capability, ...]:
    """Decode a versioned declaration array without importing application code."""
    return _decode_array(value, "capabilities")


def _decode_array(
    value: object, path: str, *, scoped: bool = False
) -> tuple[Capability, ...]:
    if not isinstance(value, list):
        raise ValueError(
            f"{path} must be an array of versioned capability declarations"
        )
    return tuple(
        _decode(declaration, f"{path}[{index}]", scoped=scoped)
        for index, declaration in enumerate(value)
    )


def _decode(raw: object, path: str, *, scoped: bool) -> Capability:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{path} must be a versioned capability object")
    declaration = cast(Mapping[object, object], raw)
    version = declaration.get("version")
    if type(version) is not int or version != _WIRE_VERSION:
        raise ValueError(f"Unsupported capability version {version!r} at {path}")
    tag = declaration.get("type")
    if not isinstance(tag, str):
        raise ValueError(f"{path}.type must be a capability type string")
    if tag in _MATCHERS:
        _check_fields(declaration, path)
        return _MATCHERS[tag]()
    if tag == "confidence_threshold":
        _check_fields(declaration, path, "value")
        value = declaration["value"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{path}.value must be a number in [0, 1]")
        try:
            return ConfidenceThreshold(value)
        except ValueError as exc:
            raise ValueError(f"{path}.value: {exc}") from exc
    if tag == "for_domain":
        _check_fields(declaration, path, "domain", "capabilities")
        if scoped:
            raise ValueError(f"Nested domain scope at {path}")
        children = _decode_array(
            declaration["capabilities"], f"{path}.capabilities", scoped=True
        )
        if not children:
            raise ValueError(f"Empty domain scope at {path}")
        domain = declaration["domain"]
        if not isinstance(domain, str):
            raise ValueError(f"{path}.domain must be a string")
        return ForDomain(domain, children)
    raise ValueError(f"Unknown capability type {tag!r} at {path}")


def _check_fields(
    declaration: Mapping[object, object], path: str, *parameters: str
) -> None:
    expected = {"type", "version", *parameters}
    if declaration.keys() != expected:
        raise ValueError(
            f"{path} requires exactly these fields: {', '.join(sorted(expected))}"
        )


def _object_schema(tag: str, **parameters: dict[str, Any]) -> dict[str, Any]:
    properties = {
        "type": {"type": "string", "const": tag},
        "version": {"type": "integer", "const": _WIRE_VERSION},
        **parameters,
    }
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def capabilities_json_schema() -> dict[str, Any]:
    """Return the array schema for the currently supported JSON wire forms."""
    leaves = [
        *(_object_schema(tag) for tag in _MATCHERS),
        _object_schema(
            "confidence_threshold", value={"type": "number", "minimum": 0, "maximum": 1}
        ),
    ]
    scope = _object_schema(
        "for_domain",
        domain={"type": "string", "pattern": r"\S"},
        capabilities={"type": "array", "items": {"oneOf": leaves}, "minItems": 1},
    )
    return {"type": "array", "items": {"oneOf": [*leaves, scope]}}
