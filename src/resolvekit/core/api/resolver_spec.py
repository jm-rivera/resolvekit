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
    ValidationInfo,
    WithJsonSchema,
    field_validator,
    model_serializer,
    model_validator,
)

from resolvekit.capabilities import Capability
from resolvekit.capabilities._declarations import Selection
from resolvekit.core.api._spec_fields import (
    Blocklist,
    Items,
    NonBlankText,
    OrderedText,
    require_ordered_items,
)
from resolvekit.core.api.output_spec import OnMissing, _validate_grammar_only
from resolvekit.core.catalogue.options import THRESHOLD_REPLACEMENT
from resolvekit.core.engine import RoutingMode
from resolvekit.core.util.sentinel import DEFAULT_BLOCKLIST, SentinelBlocklist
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
        sentinel_blocklist: SentinelBlocklist | None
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


def _spec_schema(schema: dict[str, Any]) -> None:
    # None means omitted here. An explicit null is rejected.
    selection, _null = schema["properties"]["capabilities"]["anyOf"]
    schema["properties"]["capabilities"] = selection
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
    ``"auto"`` selects the modules whose data ships with an installed package. Name
    downloaded modules in ``module_ids``.

    Use ``model_validate()`` or ``model_validate_json()`` to load configuration,
    ``model_dump_json()`` to save it, and ``model_json_schema()`` for its schema.
    Validation checks the configuration only. Module discovery, path checks,
    and output code-system validation happen when opening the resolver.

    A custom matcher is stored without its function. Pass the ``Matcher`` again
    in ``from_spec(spec, matchers=[...])``.

    ``sentinel_blocklist`` is saved as the full list of blocked texts, and ``None``
    as null. The default blocklist is left out, and a recipe without the field
    opens with the default blocklist.
    """

    model_config = ConfigDict(
        defer_build=True,
        frozen=True,
        extra="forbid",
        revalidate_instances="always",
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
    sentinel_blocklist: Blocklist = Field(
        # A factory keeps the default texts, which can change, out of the schema.
        default_factory=lambda: DEFAULT_BLOCKLIST,
        description="All blocked texts. Omit for the defaults, or null for none.",
    )
    capabilities: Selection | None = None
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
                "a recipe has no confidence_threshold field; "
                f"use {THRESHOLD_REPLACEMENT}"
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

    @model_serializer(mode="wrap")
    def _serialize(
        self, handler: SerializerFunctionWrapHandler, info: SerializationInfo
    ):
        data = handler(self)

        def requested(field: str) -> bool:
            return (info.include is None or field in info.include) and (
                info.exclude is None or field not in info.exclude
            )

        # exclude_unset and exclude_defaults would otherwise drop the version.
        if requested("version"):
            data = {"version": self.version, **data}
        if self.sentinel_blocklist == DEFAULT_BLOCKLIST:
            data.pop("sentinel_blocklist", None)
        elif self.sentinel_blocklist is None and requested("sentinel_blocklist"):
            # exclude_none would otherwise restore the default blocklist.
            data["sentinel_blocklist"] = None
        if self.capabilities is None:
            data.pop("capabilities", None)
        if self.records is None:
            data.pop("records", None)
        if not self.overlays:
            data.pop("overlays", None)
        return data
