"""Serializable declarations of the data in a resolver recipe."""

from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, TypedDict

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    WithJsonSchema,
    field_validator,
)

from resolvekit._core.api._spec_fields import (
    Items,
    NonBlankText,
    OrderedText,
    require_ordered_items,
)

__all__ = [
    "Column",
    "Datapacks",
    "EntityType",
    "Modules",
    "Overlay",
    "RecordSource",
]

_Namespace = Annotated[
    str, StringConstraints(strict=True, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
]
_OptionalColumns = Annotated[
    tuple[NonBlankText, ...], BeforeValidator(require_ordered_items)
]
_ColumnMap = dict[NonBlankText, NonBlankText]


def _check_path(value: object) -> object:
    if isinstance(value, (str, Path)) and not str(value).strip():
        raise ValueError("datapack path must not be blank")
    return value


_PackPath = Annotated[
    Path,
    BeforeValidator(_check_path),
    WithJsonSchema({"type": "string", "format": "path", "pattern": r"\S"}),
]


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


def _given(**fields: Any) -> dict[str, Any]:
    """Leave out what was not passed, so that Pydantic says which field is missing."""
    return {name: value for name, value in fields.items() if value is not None}


class Column(_Declaration):
    """Read an entity type from a named column."""

    type: Literal["column"]
    name: NonBlankText

    if TYPE_CHECKING:

        def __init__(self, name: str) -> None: ...

    else:

        def __init__(self, name: Any = None, **data: Any) -> None:
            super().__init__(**{"type": "column", **_given(name=name), **data})


class EntityType(_Declaration):
    """Use a fixed entity type for every row in an input."""

    type: Literal["literal"]
    value: NonBlankText

    if TYPE_CHECKING:

        def __init__(self, value: str) -> None: ...

    else:

        def __init__(self, value: Any = None, **data: Any) -> None:
            super().__init__(**{"type": "literal", **_given(value=value), **data})


class Modules(_Declaration):
    """Load installed modules by ID.

    ``Modules()`` loads the modules that :meth:`Resolver.auto` loads. With IDs, the
    selection means what it does in :meth:`Resolver.from_modules`.
    """

    type: Literal["modules"]
    ids: OrderedText | None = None

    def __init__(self, ids: str | Items[str] | None = None, **data: Any) -> None:
        # A saved recipe also comes through here, with its type. It holds a list.
        if isinstance(ids, str) and "type" not in data:
            ids = (ids,)
        super().__init__(**{"type": "modules", "ids": ids, **data})


class Datapacks(_Declaration):
    """Load datapack directories by path.

    Relative paths start from the working directory when the recipe opens.
    """

    type: Literal["datapacks"]
    paths: Annotated[
        tuple[_PackPath, ...],
        Field(min_length=1),
        BeforeValidator(require_ordered_items),
    ]

    if TYPE_CHECKING:

        def __init__(
            self, paths: Items[str | Path] | list[str] | list[Path]
        ) -> None: ...

    else:

        def __init__(self, paths: Any = None, **data: Any) -> None:
            super().__init__(**{"type": "datapacks", **_given(paths=paths), **data})


class _NamedInput(_Declaration):
    input: NonBlankText

    def __init__(self, input: Any = None, **data: Any) -> None:
        super().__init__(**{**_given(input=input), **data})


class _RecordOptions(TypedDict):
    name: str | list[str]
    id: str | None
    aliases: str | list[str] | None
    codes: list[str] | dict[str, str] | None
    attrs: list[str] | Literal["rest"] | None
    entity_type: Column | EntityType | None
    valid_from: str | None
    valid_until: str | None
    domain: str
    namespace: str | None
    cache: bool


class RecordSource(_NamedInput):
    """Load the records of a table bound to ``input`` at open time.

    The options mean what they do in :meth:`Resolver.from_records`. ``codes``
    is a list of columns named after their code systems, or a
    ``{system: column}`` mapping.
    """

    type: Literal["records"]
    name: NonBlankText | OrderedText
    id: NonBlankText | None = None
    aliases: NonBlankText | OrderedText | None = None
    codes: _OptionalColumns | _ColumnMap | None = None
    attrs: Literal["rest"] | OrderedText | None = None
    entity_type: Annotated[Column | EntityType, Field(discriminator="type")] | None = (
        None
    )
    valid_from: NonBlankText | None = None
    valid_until: NonBlankText | None = None
    domain: _Namespace = "custom"
    namespace: _Namespace | None = None
    cache: bool = Field(default=True, strict=True)

    @field_validator("entity_type", mode="before")
    @classmethod
    def _refuse_bare_type(cls, value: object) -> object:
        if isinstance(value, str):
            raise ValueError(
                f"write Column({value!r}) for the column that holds the types, or "
                f"EntityType({value!r}) for one type of every record"
            )
        return value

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
            valid_from: str | None = None,
            valid_until: str | None = None,
            domain: str = "custom",
            namespace: str | None = None,
            cache: bool = True,
        ) -> None: ...

    else:

        def __init__(self, input: Any = None, **data: Any) -> None:
            super().__init__(**{"type": "records", **_given(input=input), **data})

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
            "valid_from": self.valid_from,
            "valid_until": self.valid_until,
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
    valid_from: str | None
    valid_until: str | None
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
    valid_from: NonBlankText | None = None
    valid_until: NonBlankText | None = None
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
            valid_from: str | None = None,
            valid_until: str | None = None,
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
            "valid_from": self.valid_from,
            "valid_until": self.valid_until,
            "on_miss": self.on_miss,
            "namespace": self.namespace,
            "cache": self.cache,
        }
