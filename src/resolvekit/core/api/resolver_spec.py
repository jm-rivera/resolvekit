"""Serializable configuration for opening a resolver."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Literal,
    Self,
    TypedDict,
    Unpack,
    cast,
    overload,
)

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    StrictBool,
    StringConstraints,
    ValidationInfo,
    WithJsonSchema,
    field_serializer,
    field_validator,
    model_serializer,
    model_validator,
)

from resolvekit.capabilities import Capability
from resolvekit.capabilities._compiler import freeze_capabilities
from resolvekit.core.api.output_spec import OnMissing, _validate_grammar_only
from resolvekit.core.engine import RoutingMode

DEFAULT_MAX_QUERY_LENGTH = 1000
DEFAULT_CACHE_SIZE = 1024

type _Items[T] = list[T] | tuple[T, ...]
type _PathItems = _Items[Path | str] | list[Path] | list[str]


def _require_ordered_items(value: object) -> object:
    if not isinstance(value, (list, tuple)):
        raise ValueError("use a list or tuple")
    return value


def _check_path(value: object) -> object:
    if isinstance(value, (str, Path)) and not str(value).strip():
        raise ValueError("datapack path must not be blank")
    return value


_NonBlankText = Annotated[str, StringConstraints(strict=True, pattern=r"\S")]
_PackPath = Annotated[
    Path,
    BeforeValidator(_check_path),
    WithJsonSchema({"type": "string", "format": "path", "pattern": r"\S"}),
]


_OrderedText = Annotated[
    tuple[_NonBlankText, ...],
    Field(min_length=1),
    BeforeValidator(_require_ordered_items),
]
_OrderedPaths = Annotated[
    tuple[_PackPath, ...], Field(min_length=1), BeforeValidator(_require_ordered_items)
]

_Selector = Literal["auto", "lite", "modules", "datapacks"]
_SELECTOR_FIELDS = {"modules": "module_ids", "datapacks": "datapack_paths"}


if TYPE_CHECKING:

    class _SpecOptions[C: Capability](TypedDict, total=False):
        routing_mode: RoutingMode | Literal["auto", "explicit", "hybrid"]
        trace: bool
        max_query_length: int
        cache_size: int
        default_timeout: float | None
        capabilities: Sequence[C]
        default_to: str | _Items[str] | None
        on_missing: OnMissing
        warm: bool


def _source_schema(
    source: _Selector, *, required: tuple[str, ...] = (), optional: tuple[str, ...] = ()
) -> dict[str, Any]:
    properties: dict[str, Any] = {"source": {"const": source}}
    for field in [*_SELECTOR_FIELDS.values(), "domains"]:
        if field in required:
            properties[field] = {"type": "array"}
        elif field not in optional:
            properties[field] = {"type": "null"}
    return {"properties": properties, "required": list(required)}


def _spec_schema(schema: dict[str, Any]) -> None:
    from resolvekit.capabilities._wire import capabilities_json_schema

    schema["properties"]["capabilities"] = {**capabilities_json_schema(), "minItems": 1}
    schema["required"] = ["source"]
    schema["oneOf"] = [
        _source_schema("auto", optional=("domains",)),
        _source_schema("lite", optional=("module_ids",)),
        _source_schema("modules", required=("module_ids",), optional=("domains",)),
        _source_schema(
            "datapacks", required=("datapack_paths",), optional=("domains",)
        ),
    ]


class ResolverSpec(BaseModel):
    """Immutable recipe for :meth:`Resolver.from_spec`.

    Select modules or datapacks by passing one ordered collection. Pass
    ``source="auto"`` or ``source="lite"`` explicitly to use those loaders.

    Use ``model_validate()`` or ``model_validate_json()`` to load configuration,
    ``model_dump_json()`` to save it, and ``model_json_schema()`` for its schema.
    Validation checks the configuration only. Module discovery, path checks,
    and output code-system validation happen when opening the resolver.
    """

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        revalidate_instances="always",
        arbitrary_types_allowed=True,
        json_schema_extra=_spec_schema,
    )

    version: Literal[1] = 1
    source: _Selector
    module_ids: _OrderedText | None = Field(
        default=None, description="Required for modules. Optional for lite."
    )
    datapack_paths: _OrderedPaths | None = Field(
        default=None,
        description="Required for datapacks. Relative to the working directory.",
    )
    domains: _OrderedText | None = Field(
        default=None,
        description="Optional domain filter for auto, modules, and datapacks.",
    )
    routing_mode: RoutingMode = RoutingMode.AUTO
    trace: StrictBool = False
    max_query_length: int = Field(default=DEFAULT_MAX_QUERY_LENGTH, strict=True, ge=1)
    cache_size: int = Field(default=DEFAULT_CACHE_SIZE, strict=True, ge=0)
    default_timeout: float | None = Field(
        default=None, strict=True, gt=0, allow_inf_nan=False
    )
    capabilities: Annotated[
        tuple[Capability, ...] | None, WithJsonSchema({"type": "array"})
    ] = None
    default_to: _NonBlankText | _OrderedText | None = None
    on_missing: OnMissing = "auto"
    warm: StrictBool = True

    if TYPE_CHECKING:

        @overload
        def __init__[C: Capability](
            self,
            *,
            source: Literal["auto"],
            domains: _Items[str] | None = None,
            **options: Unpack[_SpecOptions[C]],
        ) -> None: ...

        @overload
        def __init__[C: Capability](
            self,
            *,
            source: Literal["lite"],
            module_ids: _Items[str] | None = None,
            **options: Unpack[_SpecOptions[C]],
        ) -> None: ...

        @overload
        def __init__[C: Capability](
            self,
            *,
            module_ids: _Items[str],
            source: Literal["modules"] = "modules",
            domains: _Items[str] | None = None,
            **options: Unpack[_SpecOptions[C]],
        ) -> None: ...

        @overload
        def __init__[C: Capability](
            self,
            *,
            datapack_paths: _PathItems,
            source: Literal["datapacks"] = "datapacks",
            domains: _Items[str] | None = None,
            **options: Unpack[_SpecOptions[C]],
        ) -> None: ...

    @model_validator(mode="before")
    @classmethod
    def _normalize_request(cls, value: Any, info: ValidationInfo) -> Any:
        if not isinstance(value, Mapping):
            return value

        fields = dict(value)
        if "confidence_threshold" in fields:
            raise ValueError(
                "a recipe has no confidence_threshold field; use "
                "capabilities=[DefaultMatching(), ConfidenceThreshold(...)]"
            )
        if "source" not in fields and info.mode != "json":
            selectors = [
                source
                for source, field in _SELECTOR_FIELDS.items()
                if fields.get(field) is not None
            ]
            if len(selectors) != 1:
                raise ValueError(
                    "provide source or exactly one of module_ids and datapack_paths"
                )
            fields["source"] = selectors[0]
        return fields

    @field_validator("version", mode="before")
    @classmethod
    def _validate_version(cls, value: object) -> object:
        # A numeric Literal accepts True and 1.0 on some Pydantic versions.
        if type(value) is not int or value != 1:
            raise ValueError(f"unsupported ResolverSpec version {value!r}; expected 1")
        return value

    @field_validator("capabilities", mode="before")
    @classmethod
    def _validate_capabilities(cls, value: object) -> tuple[Capability, ...] | None:
        if value is None:
            return None
        if not isinstance(value, Sequence) or isinstance(
            value, (str, bytes, bytearray)
        ):
            raise ValueError("capabilities must be an ordered sequence")
        if _contains_wire_objects(value):
            from resolvekit.capabilities._wire import decode_capabilities

            return decode_capabilities(value)
        from resolvekit.capabilities._wire import encode_capabilities

        try:
            selection = freeze_capabilities(cast(Sequence[Capability], value))
            if not encode_capabilities(selection):
                raise ValueError("capabilities requires at least one declaration")
            return selection
        except TypeError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("default_to")
    @classmethod
    def _validate_output_grammar(
        cls, value: str | tuple[str, ...] | None
    ) -> str | tuple[str, ...] | None:
        _validate_grammar_only(list(value) if isinstance(value, tuple) else value)
        return value

    @model_validator(mode="after")
    def _validate_source(self) -> Self:
        if self.source == "modules" and self.module_ids is None:
            raise ValueError("module_ids is required for source='modules'")
        if self.module_ids is not None and self.source not in {"lite", "modules"}:
            raise ValueError("module_ids requires source='lite' or 'modules'")
        if self.source == "datapacks" and self.datapack_paths is None:
            raise ValueError("datapack_paths is required for source='datapacks'")
        if self.datapack_paths is not None and self.source != "datapacks":
            raise ValueError("datapack_paths requires source='datapacks'")
        if self.domains is not None and self.source == "lite":
            raise ValueError("domains is not available for source='lite'")
        if self.capabilities is None and "capabilities" in self.model_fields_set:
            raise ValueError("capabilities must be a list or tuple")
        return self

    @field_serializer("capabilities", when_used="unless-none")
    def _encode_capabilities(
        self, value: tuple[Capability, ...]
    ) -> list[dict[str, object]]:
        from resolvekit.capabilities._wire import encode_capabilities

        return encode_capabilities(value)

    @model_serializer(mode="wrap")
    def _serialize(
        self, handler: SerializerFunctionWrapHandler, info: SerializationInfo
    ):
        data = handler(self)
        # exclude_unset and exclude_defaults would otherwise drop the version.
        if (info.include is None or "version" in info.include) and (
            info.exclude is None or "version" not in info.exclude
        ):
            data = {"version": self.version, **data}
        if self.capabilities is None:
            data.pop("capabilities", None)
        return data


def _contains_wire_objects(value: object) -> bool:
    return (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes, bytearray))
        and any(isinstance(item, Mapping) for item in value)
    )
