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
    GetJsonSchemaHandler,
    GetPydanticSchema,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    StrictBool,
    ValidationInfo,
    WithJsonSchema,
    field_serializer,
    field_validator,
    model_serializer,
    model_validator,
)

from resolvekit.capabilities import Capability
from resolvekit.capabilities._compiler import freeze_capabilities
from resolvekit.core.api._spec_fields import (
    Items,
    NonBlankText,
    OrderedText,
    require_ordered_items,
)
from resolvekit.core.api.output_spec import OnMissing, _validate_grammar_only
from resolvekit.core.engine import RoutingMode
from resolvekit.specs import Overlay, RecordSource

DEFAULT_MAX_QUERY_LENGTH = 1000
DEFAULT_CACHE_SIZE = 1024

type _PathItems = Items[Path | str] | list[Path] | list[str]


def _check_path(value: object) -> object:
    if isinstance(value, (str, Path)) and not str(value).strip():
        raise ValueError("datapack path must not be blank")
    return value


_PackPath = Annotated[
    Path,
    BeforeValidator(_check_path),
    WithJsonSchema({"type": "string", "format": "path", "pattern": r"\S"}),
]

_OrderedPaths = Annotated[
    tuple[_PackPath, ...], Field(min_length=1), BeforeValidator(require_ordered_items)
]

_Selector = Literal["auto", "lite", "modules", "datapacks", "records"]
_SELECTOR_FIELDS = {
    "modules": "module_ids",
    "datapacks": "datapack_paths",
    "records": "records",
}


if TYPE_CHECKING:

    class _SpecOptions(TypedDict, total=False):
        routing_mode: RoutingMode | Literal["auto", "explicit", "hybrid"]
        trace: bool
        max_query_length: int
        cache_size: int
        default_timeout: float | None
        capabilities: Sequence[Capability]
        default_to: str | Items[str] | None
        on_missing: OnMissing
        warm: bool
        overlays: Items[Overlay]


def _source_schema(
    source: _Selector, *, required: tuple[str, ...] = (), optional: tuple[str, ...] = ()
) -> dict[str, Any]:
    properties: dict[str, Any] = {"source": {"const": source}}
    for field in [*_SELECTOR_FIELDS.values(), "domains"]:
        if field in required:
            properties[field] = {"type": "object" if field == "records" else "array"}
        elif field not in optional:
            properties[field] = {"type": "null"}
    return {"properties": properties, "required": list(required)}


def _capabilities_schema(_schema: Any, handler: GetJsonSchemaHandler) -> dict[str, Any]:
    from resolvekit.capabilities._wire import WIRE

    return handler(WIRE.core_schema)


def _spec_schema(schema: dict[str, Any]) -> None:
    schema["properties"]["capabilities"].pop("default", None)
    schema["required"] = ["source"]
    schema["oneOf"] = [
        _source_schema("auto", optional=("domains",)),
        _source_schema("lite", optional=("module_ids",)),
        _source_schema("modules", required=("module_ids",), optional=("domains",)),
        _source_schema(
            "datapacks", required=("datapack_paths",), optional=("domains",)
        ),
        _source_schema("records", required=("records",)),
    ]
    schema["allOf"] = [
        {
            "if": {
                "properties": {"overlays": {"minItems": 1}},
                "required": ["overlays"],
            },
            "then": {"properties": {"domains": {"maxItems": 1}}},
        },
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
        defer_build=True,
        frozen=True,
        extra="forbid",
        revalidate_instances="always",
        arbitrary_types_allowed=True,
        json_schema_extra=_spec_schema,
    )

    version: Literal[1] = 1
    source: _Selector
    module_ids: OrderedText | None = Field(
        default=None, description="Required for modules. Optional for lite."
    )
    datapack_paths: _OrderedPaths | None = Field(
        default=None,
        description="Required for datapacks. Relative to the working directory.",
    )
    records: RecordSource | None = Field(default=None)
    overlays: Annotated[
        tuple[Overlay, ...], BeforeValidator(require_ordered_items)
    ] = ()
    domains: OrderedText | None = Field(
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
        tuple[Capability, ...] | None,
        GetPydanticSchema(get_pydantic_json_schema=_capabilities_schema),
    ] = None
    default_to: NonBlankText | OrderedText | None = None
    on_missing: OnMissing = "auto"
    warm: StrictBool = True

    if TYPE_CHECKING:

        @overload
        def __init__(
            self,
            *,
            source: Literal["auto"],
            domains: Items[str] | None = None,
            **options: Unpack[_SpecOptions],
        ) -> None: ...

        @overload
        def __init__(
            self,
            *,
            source: Literal["lite"],
            module_ids: Items[str] | None = None,
            **options: Unpack[_SpecOptions],
        ) -> None: ...

        @overload
        def __init__(
            self,
            *,
            module_ids: Items[str],
            source: Literal["modules"] = "modules",
            domains: Items[str] | None = None,
            **options: Unpack[_SpecOptions],
        ) -> None: ...

        @overload
        def __init__(
            self,
            *,
            datapack_paths: _PathItems,
            source: Literal["datapacks"] = "datapacks",
            domains: Items[str] | None = None,
            **options: Unpack[_SpecOptions],
        ) -> None: ...

        @overload
        def __init__(
            self,
            *,
            records: RecordSource,
            source: Literal["records"] = "records",
            **options: Unpack[_SpecOptions],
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
                    "provide source or exactly one of module_ids, datapack_paths, and records"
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

    @field_validator("capabilities", mode="plain")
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
        if self.source == "records" and self.records is None:
            raise ValueError("records is required for source='records'")
        if self.records is not None and self.source != "records":
            raise ValueError("records requires source='records'")
        if self.domains is not None and self.records is not None:
            raise ValueError("select the domain on RecordSource for source='records'")
        if self.overlays and self.domains is not None and len(self.domains) != 1:
            raise ValueError(
                "overlays require one selected domain; narrow the domains filter"
            )
        declarations = (
            (self.records, *self.overlays)
            if self.records is not None
            else self.overlays
        )
        names = [entry.input for entry in declarations]
        if len(set(names)) != len(names):
            raise ValueError("record input names must be distinct")
        if self.capabilities is None and "capabilities" in self.model_fields_set:
            raise ValueError("capabilities must be an ordered sequence")
        return self

    @field_serializer("capabilities", when_used="unless-none")
    def _encode_capabilities(self, value: tuple[Capability, ...]):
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
        if self.records is None:
            data.pop("records", None)
        if not self.overlays:
            data.pop("overlays", None)
        return data


def _contains_wire_objects(value: object) -> bool:
    return (
        isinstance(value, Sequence)
        and not isinstance(value, (str, bytes, bytearray))
        and any(isinstance(item, Mapping) for item in value)
    )
