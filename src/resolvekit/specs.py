"""Serializable declarations for named data supplied to a resolver recipe."""

from typing import TYPE_CHECKING, Annotated, Any, Literal, TypedDict

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

from resolvekit.core.api._spec_fields import (
    Items,
    NonBlankText,
    OrderedText,
    require_ordered_items,
)

__all__ = ["Column", "EntityType", "Overlay", "RecordSource"]

_Namespace = Annotated[
    str, StringConstraints(strict=True, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
]
_OptionalColumns = Annotated[
    tuple[NonBlankText, ...], BeforeValidator(require_ordered_items)
]
_ColumnMap = dict[NonBlankText, NonBlankText]


def _copy_codes(
    codes: tuple[str, ...] | dict[str, str] | None,
) -> list[str] | dict[str, str] | None:
    if codes is None:
        return None
    return dict(codes) if isinstance(codes, dict) else list(codes)


class _Declaration(BaseModel):
    model_config = ConfigDict(
        defer_build=True, frozen=True, extra="forbid", revalidate_instances="always"
    )


class Column(_Declaration):
    """Read an entity type from a named column."""

    type: Literal["column"]
    name: NonBlankText

    def __init__(self, name: str, **data: Any) -> None:
        super().__init__(**{"type": "column", "name": name, **data})


class EntityType(_Declaration):
    """Use a fixed entity type for every row in an input."""

    type: Literal["literal"]
    value: NonBlankText

    def __init__(self, value: str, **data: Any) -> None:
        super().__init__(**{"type": "literal", "value": value, **data})


class _NamedInput(_Declaration):
    input: NonBlankText

    def __init__(self, input: str, **data: Any) -> None:
        super().__init__(**{"input": input, **data})


class _RecordOptions(TypedDict):
    name: str | list[str]
    id: str | None
    aliases: str | list[str] | None
    codes: list[str] | dict[str, str] | None
    attrs: list[str] | Literal["rest"] | None
    entity_type: Column | EntityType | None
    domain: str
    namespace: str | None
    cache: bool


class RecordSource(_NamedInput):
    """Build the base catalogue from a table bound to ``input`` at open time.

    The options mean what they do in :meth:`Resolver.from_records`. ``codes``
    is a list of columns named after their code systems, or a
    ``{system: column}`` mapping.
    """

    name: NonBlankText | OrderedText
    id: NonBlankText | None = None
    aliases: NonBlankText | OrderedText | None = None
    codes: _OptionalColumns | _ColumnMap | None = None
    attrs: Literal["rest"] | OrderedText | None = None
    entity_type: Annotated[Column | EntityType, Field(discriminator="type")] | None = (
        None
    )
    domain: _Namespace = "custom"
    namespace: _Namespace | None = None
    cache: bool = Field(default=True, strict=True)

    if TYPE_CHECKING:

        def __init__(
            self,
            input: str,
            *,
            name: str | Items[str],
            id: str | None = None,
            aliases: str | Items[str] | None = None,
            codes: Items[str] | dict[str, str] | None = None,
            attrs: Items[str] | Literal["rest"] | None = None,
            entity_type: Column | EntityType | None = None,
            domain: str = "custom",
            namespace: str | None = None,
            cache: bool = True,
        ) -> None: ...

    def _loader_options(self) -> _RecordOptions:
        return {
            "name": list(self.name) if isinstance(self.name, tuple) else self.name,
            "id": self.id,
            "aliases": list(self.aliases)
            if isinstance(self.aliases, tuple)
            else self.aliases,
            "codes": _copy_codes(self.codes),
            "attrs": list(self.attrs) if isinstance(self.attrs, tuple) else self.attrs,
            "entity_type": self.entity_type,
            "domain": self.domain,
            "namespace": self.namespace,
            "cache": self.cache,
        }


class _OverlayOptions(TypedDict):
    link_on: list[str]
    columns: dict[str, str] | None
    add_codes: list[str] | dict[str, str] | None
    add_aliases: str | list[str] | None
    add_attrs: list[str] | Literal["rest"] | None
    on_miss: Literal["mint", "skip", "error"]
    namespace: str | None
    cache: bool


class Overlay(_NamedInput):
    """Link a named table to the immediately preceding resolver catalogue.

    The options mean what they do in :meth:`Resolver.augment`. ``columns`` maps
    a role or code system to the column that holds it. ``add_codes`` is a list
    of code systems, or a ``{system: column}`` mapping.
    """

    link_on: OrderedText
    columns: _ColumnMap | None = None
    add_codes: _OptionalColumns | _ColumnMap | None = None
    add_aliases: NonBlankText | OrderedText | None = None
    add_attrs: Literal["rest"] | OrderedText | None = None
    on_miss: Literal["mint", "skip", "error"] = "skip"
    namespace: _Namespace | None = None
    cache: bool = Field(default=True, strict=True)

    if TYPE_CHECKING:

        def __init__(
            self,
            input: str,
            *,
            link_on: Items[str],
            columns: dict[str, str] | None = None,
            add_codes: Items[str] | dict[str, str] | None = None,
            add_aliases: str | Items[str] | None = None,
            add_attrs: Items[str] | Literal["rest"] | None = None,
            on_miss: Literal["mint", "skip", "error"] = "skip",
            namespace: str | None = None,
            cache: bool = True,
        ) -> None: ...

    @field_validator("link_on")
    @classmethod
    def _unique_link_systems(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("link_on system names must be distinct")
        return value

    def _loader_options(self) -> _OverlayOptions:
        return {
            "link_on": list(self.link_on),
            "columns": dict(self.columns) if self.columns is not None else None,
            "add_codes": _copy_codes(self.add_codes),
            "add_aliases": list(self.add_aliases)
            if isinstance(self.add_aliases, tuple)
            else self.add_aliases,
            "add_attrs": list(self.add_attrs)
            if isinstance(self.add_attrs, tuple)
            else self.add_attrs,
            "on_miss": self.on_miss,
            "namespace": self.namespace,
            "cache": self.cache,
        }
