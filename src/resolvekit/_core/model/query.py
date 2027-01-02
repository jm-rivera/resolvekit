"""Query and Context models for resolution requests."""

import sys
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Annotated, Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

from resolvekit._core.entity_types import check_entity_types
from resolvekit._core.util.dates import coerce_as_of
from resolvekit._core.util.lookup_input import without_lone_surrogates

AttributeValue = str | int | float | bool


class NormalizedText(BaseModel):
    """Normalized text with original preserved.

    Value object that holds both the original input text and its
    normalized form for matching.
    """

    model_config = ConfigDict(frozen=True)

    original: str = Field(..., min_length=1, description="Original input text")
    normalized: str = Field(
        ..., min_length=1, description="Normalized text for matching"
    )


class Query(BaseModel):
    """A resolution query.

    Attributes:
        raw_text: The original input text to resolve
        normalized: Normalized form produced by normalization step
        domains: Optional set of domain types to search (e.g., {"geo", "org"})
        query_id: Unique identifier for this query (auto-generated)
    """

    model_config = ConfigDict(frozen=True)

    raw_text: str = Field(..., min_length=1, description="Original input text")
    normalized: NormalizedText = Field(..., description="Normalized text")
    domains: frozenset[str] | None = Field(
        default=None, description="Optional domain types to search"
    )
    query_id: str = Field(
        default_factory=lambda: str(uuid4()),
        description="Unique query identifier for tracing",
    )
    # The text before quotation marks around it and unseen characters were left out.
    _typed: str | None = PrivateAttr(default=None)

    @property
    def _typed_text(self) -> str:
        return self.raw_text if self._typed is None else self._typed


def _plain(value: Any) -> Any:
    """Return the Python value of a NumPy scalar or array, and anything else as it is."""
    numpy = sys.modules.get("numpy")
    if numpy is not None and isinstance(value, (numpy.generic, numpy.ndarray)):
        return value.tolist()
    return value


def _attribute_value(value: Any) -> AttributeValue:
    """Return *value*, or refuse a type that Pydantic would turn into another one.

    ``Decimal("1.0")`` would become a float and could then match a stored ``1``.
    """
    value = _plain(value)
    if not isinstance(value, AttributeValue):
        raise ValueError(
            "attribute values must be text, numbers or booleans, "
            f"got {type(value).__name__}"
        )
    return value


def _hint_value(name: object, value: Any) -> AttributeValue:
    value = _plain(value)
    if not isinstance(value, AttributeValue):
        raise ValueError(
            f"hints[{name!r}] must be one text, number or boolean, "
            f"got {type(value).__name__}"
        )
    return value


def _typed(value: Any) -> tuple:
    """Return a key that tells ``1`` from ``True`` and ``1.0``."""
    if isinstance(value, tuple):
        return tuple(_typed(item) for item in value)
    return type(value), value


@dataclass(frozen=True, slots=True)
class PackScopes:
    """What a call searches in the packs that it does not search as a whole.

    Attributes:
        types: The types to search, by pack. None is every type.
        guests: The packs that are searched only for entities that belong to the
            domain of another pack.
    """

    types: Mapping[str, frozenset[str] | None]
    guests: frozenset[str]


class ResolutionContext(BaseModel):
    """Domain-agnostic context for resolution.

    Provides hints and constraints that domain packs interpret.
    Keep this small and stable - domain-specific logic belongs in packs.

    Attributes:
        as_of: Point-in-time for temporal validity checks
        entity_types: Entity type hints (e.g., {"geo.country", "geo.admin1"})
        parent_ids: IDs of containers. A group, a region or a container in your own
            data can also be given by its name
        country: ISO 3166-1 alpha-2 or alpha-3 country code hint, used by geo and org
        attributes: Values that the stored attributes must have, such as
            ``{"gender": "Female"}``. A list accepts any of its values. A record
            without the attribute does not match. Values are compared exactly
        hints: Values for capabilities of your own, which declare the keys that they read.
            The loaded data never uses them
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    as_of: date | None = Field(default=None, description="Point-in-time for validity")
    entity_types: frozenset[str] | None = Field(
        default=None, description="Entity type hints"
    )
    parent_ids: list[str] | None = Field(
        default=None, description="Parent/container entity hints"
    )
    country: str | None = Field(
        default=None,
        description=(
            "ISO 3166-1 country code hint — alpha-2 (e.g. 'US') or"
            " alpha-3 (e.g. 'USA'). Stored uppercased; length disambiguates the form."
            " Accepts the country itself and the places inside it."
        ),
    )
    attributes: dict[
        str, AttributeValue | Annotated[tuple[AttributeValue, ...], Field(min_length=1)]
    ] = Field(default_factory=dict, description="Values of stored attributes")
    hints: Mapping[str, AttributeValue] = Field(
        default_factory=dict,
        description="Values that only capabilities of your own read",
    )
    # Set by MultiPackRunner.scoped() on a copy of the context that the caller gave.
    _scopes: PackScopes | None = PrivateAttr(default=None)

    if TYPE_CHECKING:
        # What the validators accept. The annotations of the fields say what they hold.
        def __init__(
            self,
            *,
            as_of: date | str | None = None,
            entity_types: AbstractSet[str] | list[str] | tuple[str, ...] | None = None,
            parent_ids: AbstractSet[str] | list[str] | tuple[str, ...] | None = None,
            country: str | None = None,
            attributes: Mapping[str, AttributeValue | Sequence[AttributeValue]] = ...,
            hints: Mapping[str, AttributeValue | None] = ...,
        ) -> None: ...

    @field_validator("as_of", mode="before")
    @classmethod
    def _check_as_of(cls, value: Any) -> date | None:
        try:
            return coerce_as_of(value)
        except TypeError as error:
            raise ValueError(str(error)) from error

    @field_validator("entity_types", mode="before")
    @classmethod
    def _reject_bare_string_entity_types(cls, value: Any) -> Any:
        # A plain str is iterable, so frozenset[str] would silently accept it
        # as a set of characters. Force callers to pass a collection.
        if isinstance(value, str):
            raise ValueError(
                "entity_types must be a collection of strings, not a single string"
            )
        return value

    @field_validator("entity_types")
    @classmethod
    def _check_entity_types(cls, value: frozenset[str] | None) -> frozenset[str] | None:
        # An empty set is no filter, as an empty parent_ids is.
        return value and check_entity_types(value, argument="entity_types")

    @field_validator("parent_ids")
    @classmethod
    def _make_parents_encodable(cls, value: list[str] | None) -> list[str] | None:
        return value and [without_lone_surrogates(parent) for parent in value]

    @field_validator("attributes", mode="before")
    @classmethod
    def _check_attribute_values(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        checked = {}
        for name, given in value.items():
            if isinstance(given, (Sequence, AbstractSet)) and not isinstance(
                given, (str, bytes)
            ):
                checked[name] = tuple(_attribute_value(item) for item in given)
                continue
            wanted = _plain(given)
            if isinstance(wanted, Iterable) and not isinstance(
                wanted, (str, bytes, Mapping)
            ):
                raise ValueError(
                    f"attributes[{name!r}] is a {type(given).__name__}. For one value "
                    "for each row, pass a Series or a NumPy array to bulk(). To accept "
                    "any of several values, pass a list"
                )
            checked[name] = _attribute_value(wanted)
        return checked

    @field_validator("hints", mode="before")
    @classmethod
    def _check_hints(cls, value: Any) -> Any:
        if not isinstance(value, Mapping):
            return value
        # As for the other keys, None is no value.
        return {
            name: _hint_value(name, given)
            for name, given in value.items()
            if given is not None
        }

    @field_validator("country", mode="before")
    @classmethod
    def _validate_country(cls, value: Any) -> Any:
        if value is None:
            return value
        if not isinstance(value, str):
            raise ValueError("country must be a string")
        if not value.isalpha():
            raise ValueError(
                f"country must be an ISO 3166-1 alpha-2 or alpha-3 code"
                f" (two or three letters), got {value!r}"
            )
        if len(value) in (2, 3):
            return value.upper()
        raise ValueError(
            f"country must be an ISO 3166-1 alpha-2 or alpha-3 code"
            f" (two or three letters), got {value!r}"
        )

    def _cache_key(self) -> tuple:  # type: ignore[type-arg]
        """Return a stable, content-based hashable key for dedup and cache keying.

        The query cache and bulk deduplication use it so that equal contexts
        share an entry. Per-row bulk context builds a new instance for each row
        signature.
        """
        return (
            self.as_of,
            self.entity_types,
            tuple(self.parent_ids) if self.parent_ids is not None else (),
            self.country,
            tuple(
                (key, _typed(value)) for key, value in sorted(self.attributes.items())
            ),
            # Present only when set, so the usual key stays short.
            *(
                (tuple((k, _typed(v)) for k, v in sorted(self.hints.items())),)
                if self.hints
                else ()
            ),
        )

    def _detached(self) -> "ResolutionContext":
        """Return a context that the caller cannot change."""
        return self.model_copy(deep=True)

    def _types_in(self, pack_id: str) -> frozenset[str] | None:
        """Return the types to search in one pack. None is every type."""
        if self._scopes is not None and pack_id in self._scopes.types:
            return self._scopes.types[pack_id]
        return self.entity_types

    def _names_whole(self, pack_id: str) -> bool:
        """Whether ``entity_types`` has the domain of the pack, as in ``["geo"]``."""
        return self._scopes is not None and self._scopes.types.get(pack_id, ()) is None

    def _is_guest(self, *packs: str) -> bool:
        """Whether the call searches *packs* only for the domains of other packs."""
        return self._scopes is not None and self._scopes.guests.issuperset(packs)

    def _with_scopes(self, scopes: PackScopes | None) -> "ResolutionContext":
        if self._scopes == scopes:
            return self
        copy = self.model_copy()
        copy._scopes = scopes
        return copy

    def _keys_in_use(self) -> frozenset[str]:
        """Return the fields that hold a value."""
        return frozenset(
            name for name in ResolutionContext.model_fields if getattr(self, name)
        )

    def replace(self, **updates: Any) -> "ResolutionContext":
        """Return a new ResolutionContext with the specified fields replaced.

        Runs full validation on *updates* and returns an independent instance
        whose mutable fields are deep-copied from the source.
        """
        data = self.model_dump()
        data.update(updates)
        return type(self).model_validate(data)


class _SpanContext(ResolutionContext):
    """The packs that detected a mention own it, even when others have its types.

    Keep that scope through caching and explanation replay without exposing
    an extra public option.
    """

    detected_packs: frozenset[str] = Field(exclude=True)
    # The types of the entities with the detected name. They show that short text is
    # a name, and do not filter the candidates as ``entity_types`` does.
    detected_types: frozenset[str] = Field(default=frozenset(), exclude=True)

    def _detached(self) -> "ResolutionContext":
        # parse() makes it, so no caller has it. A copy for each mention takes time.
        return self

    def _cache_key(self) -> tuple:
        return (
            *super()._cache_key(),
            self.detected_packs,
            self.detected_types,
        )
