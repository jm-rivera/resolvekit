"""Serializable configuration for opening a resolver."""

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    StrictBool,
    model_serializer,
    model_validator,
)

from resolvekit._core.api._spec_fields import (
    Blocklist,
    Items,
    require_ordered_items,
)
from resolvekit._core.catalogue.options import REMOVED_OPTIONS
from resolvekit._core.util.saved_format import check_format_version
from resolvekit._core.util.sentinel import DEFAULT_BLOCKLIST, SentinelBlocklist
from resolvekit.capabilities import Capability
from resolvekit.capabilities._declarations import Selection
from resolvekit.specs import Datapacks, Modules, Overlay, RecordSource

DEFAULT_MAX_QUERY_LENGTH = 1000
DEFAULT_CACHE_SIZE = 1024

Source = Modules | Datapacks | RecordSource

# What to write instead of each removed recipe field.
_REMOVED_FIELDS = REMOVED_OPTIONS | {
    "source": (
        "list the data in sources: Modules() for 'auto', the four country-level "
        "modules for 'lite', Modules([...]) for 'modules', Datapacks([...]) for "
        "'datapacks' and RecordSource(...) for 'records'"
    ),
    "module_ids": "use sources=[Modules([...])]",
    "datapack_paths": "use sources=[Datapacks([...])]",
    "records": "use sources=[RecordSource(...)]",
    "domains": "list only the wanted modules, datapacks and tables in sources",
}


def _spec_schema(schema: dict[str, Any]) -> None:
    # None means omitted here. An explicit null is rejected.
    selection, _null = schema["properties"]["capabilities"]["anyOf"]
    schema["properties"]["capabilities"] = selection


def _repeated(names: Sequence[str]) -> list[str]:
    return sorted(name for name, count in Counter(names).items() if count > 1)


class ResolverSpec(BaseModel):
    """Immutable recipe for :meth:`Resolver.from_spec`.

    ``sources`` lists the data, and the resolver holds all of it. Each entry is
    ``Modules``, ``Datapacks`` or ``RecordSource`` from ``resolvekit.specs``.
    Sources can share a domain. The modules load first, and the other sources
    follow in the order given.

    Use ``model_validate()`` or ``model_validate_json()`` to load configuration,
    ``model_dump_json()`` to save it, and ``model_json_schema()`` for its schema.
    Validation checks the configuration only. Module discovery and path
    checks happen when opening the resolver.

    A capability of your own is stored without its code. Pass its class again in
    ``from_spec(spec, capability_types=[...])``.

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
    sources: Annotated[
        tuple[Annotated[Source, Field(discriminator="type")], ...],
        Field(min_length=1),
        BeforeValidator(require_ordered_items),
    ]
    overlays: Annotated[
        tuple[Overlay, ...], BeforeValidator(require_ordered_items)
    ] = ()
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
    warm: StrictBool = True

    if TYPE_CHECKING:

        def __init__(
            self,
            *,
            sources: Items[Source]
            | list[Modules]
            | list[Datapacks]
            | list[RecordSource],
            overlays: Items[Overlay] = (),
            trace: bool = False,
            max_query_length: int = DEFAULT_MAX_QUERY_LENGTH,
            cache_size: int = DEFAULT_CACHE_SIZE,
            default_timeout: float | None = None,
            sentinel_blocklist: SentinelBlocklist | None = DEFAULT_BLOCKLIST,
            capabilities: Sequence[Capability] = ...,
            warm: bool = True,
        ) -> None: ...

    @model_validator(mode="before")
    @classmethod
    def _check_fields(cls, value: Any) -> Any:
        if not isinstance(value, Mapping):
            return value

        if "version" in value:
            check_format_version(value["version"], kind="ResolverSpec")
        for name, replacement in _REMOVED_FIELDS.items():
            if name in value:
                raise ValueError(f"a recipe has no {name} field; {replacement}")
        return value

    @model_validator(mode="after")
    def _check_names(self) -> Self:
        tables = self._tables()
        names = [table.input for table in (*tables, *self.overlays)]
        if repeated := _repeated(names):
            raise ValueError(
                f"several tables have the input name {repeated!r}; give each "
                "RecordSource and Overlay a name of its own"
            )
        if repeated := _repeated([t.namespace or t.domain for t in tables]):
            raise ValueError(
                f"several record sources have the namespace {repeated!r}, which is the "
                "domain by default; set a different namespace= on each RecordSource"
            )
        if self.capabilities is None and "capabilities" in self.model_fields_set:
            raise ValueError("capabilities must be an ordered sequence")
        return self

    def _tables(self) -> tuple[RecordSource, ...]:
        """Return the sources that need a table in ``inputs``."""
        return tuple(s for s in self.sources if isinstance(s, RecordSource))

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
        if not self.overlays:
            data.pop("overlays", None)
        return data
