"""Versioned JSON forms for capability recipes."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
)

from resolvekit.capabilities._declarations import (
    Capability,
    CompositeCapability,
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FullTextSearch,
    FuzzyMatching,
    _copy_selection,
    _ExpandedComposite,
    _FrozenCapabilities,
    freeze_capabilities,
)
from resolvekit.capabilities._source import (
    SourceCapability,
    _SourceDescriptor,
    _SourceFields,
)

_MatcherTag = Literal[
    "default_matching", "exact_matching", "full_text_search", "fuzzy_matching"
]
_MATCHERS: dict[_MatcherTag, type[Capability]] = {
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
    return _encode_array(freeze_capabilities(capabilities), "capabilities")


def _encode_array(
    capabilities: tuple[Capability, ...], path: str, *, scoped: bool = False
) -> list[dict[str, object]]:
    entries = []
    for index, declaration in enumerate(capabilities):
        entry_path = f"{path}[{index}]"
        if isinstance(declaration, CompositeCapability):
            entries.extend(
                _encode_array(declaration.expand(), entry_path, scoped=scoped)
            )
        else:
            entries.append(_encode(declaration, entry_path, scoped=scoped))
    return entries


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
        children = _encode_array(
            declaration.capabilities, f"{path}.capabilities", scoped=True
        )
        if not children:
            raise ValueError(f"Empty domain scope at {path}")
        return {
            "type": "for_domain",
            "version": _WIRE_VERSION,
            "domain": declaration.domain,
            "capabilities": children,
        }
    descriptor = (
        declaration._descriptor
        if isinstance(declaration, SourceCapability)
        else declaration
    )
    if isinstance(descriptor, _SourceDescriptor):
        return {
            "type": "source",
            "version": _WIRE_VERSION,
            "id": descriptor.id,
            "source_version": descriptor.version,
            "domain": descriptor.domain,
            "provides": descriptor.provides,
            "requires_code_system": descriptor.requires_code_system,
            "implementation": descriptor.implementation,
            "parameters": descriptor.parameters,
        }
    raise TypeError(f"Unsupported capability {cls.__name__} at {path}")


# Numeric Literal accepts True and 1.0 in some supported Pydantic versions.
_Version = Annotated[int, Field(strict=True, ge=_WIRE_VERSION, le=_WIRE_VERSION)]


class _Declaration(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    version: _Version


class _Matcher(_Declaration):
    type: _MatcherTag

    def decode(self) -> Capability:
        return _MATCHERS[self.type]()


class _Threshold(_Declaration):
    type: Literal["confidence_threshold"]
    value: float = Field(ge=0, le=1, allow_inf_nan=False)

    def decode(self) -> ConfidenceThreshold:
        return ConfidenceThreshold(self.value)


class _Source(_SourceFields):
    type: Literal["source"]
    version: _Version

    def decode(self) -> _SourceDescriptor:
        return self.descriptor()


def _array(value: object) -> object:
    return list(value) if isinstance(value, tuple) else value


_Leaf = Annotated[_Matcher | _Threshold | _Source, Field(discriminator="type")]


class _Scope(_Declaration):
    type: Literal["for_domain"]
    domain: str = Field(pattern=r"\S")
    capabilities: Annotated[list[_Leaf], Field(min_length=1), BeforeValidator(_array)]

    def decode(self) -> ForDomain:
        return ForDomain(
            self.domain, tuple(child.decode() for child in self.capabilities)
        )


_Entry = Annotated[
    _Matcher | _Threshold | _Source | _Scope, Field(discriminator="type")
]
WIRE = TypeAdapter(Annotated[list[_Entry], Field(min_length=1, strict=True)])


def decode_capabilities(value: object) -> tuple[Capability, ...]:
    """Decode a versioned declaration array without importing application code."""
    try:
        entries = WIRE.validate_python(_array(value))
    except ValidationError as exc:
        error = exc.errors(include_url=False, include_input=False)[0]
        path = "capabilities" + "".join(
            f"[{part}]" if isinstance(part, int) else f".{part}"
            for part in error["loc"]
        )
        raise ValueError(f"{path}: {error['msg']}") from exc
    declarations = []
    for index, entry in enumerate(entries):
        try:
            declarations.append(entry.decode())
        except ValueError as exc:
            raise ValueError(f"capabilities[{index}]: {exc}") from exc
    return freeze_capabilities(declarations)


def bind_capabilities(
    capabilities: tuple[Capability, ...], bindings: Sequence[SourceCapability]
) -> tuple[Capability, ...]:
    """Resolve wire descriptors against explicit bindings without running factories."""
    available = {}
    for binding in _copy_selection(bindings, "extensions"):
        if not isinstance(binding, SourceCapability):
            raise TypeError("Source bindings must be SourceCapability objects")
        if binding.id in available:
            raise ValueError(f"Duplicate trusted binding for source {binding.id!r}")
        available[binding.id] = binding

    used: set[str] = set()

    def bind(declaration: Capability) -> Capability:
        if isinstance(declaration, ForDomain):
            return ForDomain(
                declaration.domain,
                tuple(bind(child) for child in declaration.capabilities),
            )
        if isinstance(declaration, _ExpandedComposite):
            return _ExpandedComposite(
                declaration.label, tuple(bind(child) for child in declaration.expand())
            )
        if isinstance(declaration, _SourceDescriptor):
            binding = available.get(declaration.id)
            if binding is None:
                raise ValueError(
                    f"Missing trusted binding for source {declaration.id!r}"
                )
            if binding._descriptor != declaration:
                raise ValueError(
                    f"Trusted binding for source {declaration.id!r} does not match the declared descriptor"
                )
            used.add(declaration.id)
            return binding
        return declaration

    bound = _FrozenCapabilities(
        bind(declaration) for declaration in freeze_capabilities(capabilities)
    )
    unused = available.keys() - used
    if unused:
        raise ValueError(f"Unused trusted source bindings: {', '.join(sorted(unused))}")
    return bound
