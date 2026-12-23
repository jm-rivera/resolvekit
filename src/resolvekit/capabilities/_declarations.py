"""Immutable public declarations for matching and decisions."""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from numbers import Real
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    GetCoreSchemaHandler,
    ValidatorFunctionWrapHandler,
    WrapValidator,
)
from pydantic_core import CoreSchema


class Capability:
    """A declaration of matching behavior or decision policy."""

    __slots__ = ()
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid", revalidate_instances="always"
    )

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: type[Capability], handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        """Require and always save ``type``, which Python callers cannot set."""
        schema = handler(source)
        declaration: Any = handler.resolve_ref_schema(schema)
        for item in declaration["schema"]["fields"]:
            # A class used twice may arrive with its schema already adapted.
            if item["name"] == "type" and item["schema"]["type"] == "default":
                item["init"] = True
                item["schema"] = item["schema"]["schema"]
        return schema


@dataclass(frozen=True, slots=True)
class ExactMatching(Capability):
    """Look up eligible stored codes, names and aliases."""

    type: Literal["exact_matching"] = field(
        default="exact_matching", init=False, repr=False
    )


@dataclass(frozen=True, slots=True)
class FullTextSearch(Capability):
    """Retrieve candidates through the domain's full-text index."""

    type: Literal["full_text_search"] = field(
        default="full_text_search", init=False, repr=False
    )


@dataclass(frozen=True, slots=True)
class FuzzyMatching(Capability):
    """Enable the domain's approximate retrieval and reranking together."""

    type: Literal["fuzzy_matching"] = field(
        default="fuzzy_matching", init=False, repr=False
    )


@dataclass(frozen=True, slots=True)
class DefaultMatching(Capability):
    """Use each target pack's current default matching recipe."""

    type: Literal["default_matching"] = field(
        default="default_matching", init=False, repr=False
    )


@dataclass(frozen=True, slots=True)
class ConfidenceThreshold(Capability):
    """Set the ordinary decision threshold on a target pack's score scale."""

    type: Literal["confidence_threshold"] = field(
        default="confidence_threshold", init=False, repr=False
    )
    value: Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)]

    def __post_init__(self) -> None:
        value = self.value
        if (
            isinstance(value, bool)
            or not isinstance(value, Real)
            or not 0 <= value <= 1
            or not math.isfinite(value)
        ):
            raise ValueError(
                f"ConfidenceThreshold requires a finite real number in [0, 1], got {value!r}"
            )
        # Normalize numeric subclasses and negative zero for serialization.
        object.__setattr__(self, "value", float(value) or 0.0)


def preferred_types(
    value: str | Collection[str], *, name: str = "prefer_types"
) -> frozenset[str]:
    """Validate the entity types of a preference.

    Args:
        value: One entity type or a collection of them.
        name: What the caller set, for the error message.

    Raises:
        ValueError: If there is no type or a blank one.
        TypeError: If *value* is not a string or a collection of strings.
    """
    kinds = [value] if isinstance(value, str) else value
    if not isinstance(kinds, Collection) or not all(isinstance(k, str) for k in kinds):
        raise TypeError(
            f"{name} must be an entity type or a collection of them, such as "
            f"['org.development_finance_provider']; got {value!r}"
        )
    if not kinds or not all(kind.strip() for kind in kinds):
        raise ValueError(f"{name} must name at least one entity type, and none blank")
    return frozenset(kinds)


def _ordered(value: object) -> object:
    is_ordered = isinstance(value, Sequence) and not isinstance(value, (str, bytes))
    return tuple(value) if is_ordered else value


def _reject_subclass(value: object, handler: ValidatorFunctionWrapHandler) -> object:
    declaration = handler(value)
    if isinstance(value, Capability) and type(declaration) is not type(value):
        raise ValueError(f"Unsupported capability {type(value).__name__}")
    return declaration


def _without_version(value: object) -> object:
    """Read a declaration of the first saved form, which had a version in each."""
    if not isinstance(value, Mapping):
        return value
    if value.get("type") == "source":
        raise ValueError(
            "this selection was saved with a SourceCapability, which no longer "
            "exists. Use a CandidateSource in a domain pack"
        )
    version = value.get("version")
    # True equals 1, and is not a version.
    if type(version) is not int or version != 1:
        return value
    return {key: item for key, item in value.items() if key != "version"}


_BY_TYPE = (
    Field(discriminator="type"),
    WrapValidator(_reject_subclass),
    BeforeValidator(_without_version),
)
# Strict tuples reject sets and iterators.
_NONEMPTY = (Field(strict=True, min_length=1), BeforeValidator(_ordered))


@dataclass(frozen=True, slots=True, init=False)
class PreferTypes(Capability):
    """Break ties between exact matches in favour of these entity types.

    A subtype counts as its parent type. ``prefer_types=`` replaces this
    preference for one call, and ``prefer_types=None`` turns it off.
    """

    type: Literal["prefer_types"] = field(
        default="prefer_types", init=False, repr=False
    )
    types: Annotated[
        tuple[Annotated[str, Field(strict=True, pattern=r"\S")], ...], *_NONEMPTY
    ]

    def __init__(self, types: str | Collection[str]) -> None:
        object.__setattr__(self, "type", "prefer_types")
        object.__setattr__(self, "types", types)
        self.__post_init__()

    def __post_init__(self) -> None:
        # The order has no meaning, so equal preferences are saved alike.
        types = tuple(sorted(preferred_types(self.types, name="PreferTypes")))
        object.__setattr__(self, "types", types)


_Unscoped = (
    ExactMatching
    | FullTextSearch
    | FuzzyMatching
    | DefaultMatching
    | ConfidenceThreshold
    | PreferTypes
)


@dataclass(frozen=True, slots=True, init=False)
class ForDomain(Capability):
    """Contribute an explicit group to a single active domain."""

    type: Literal["for_domain"] = field(default="for_domain", init=False, repr=False)
    domain: Annotated[str, Field(strict=True, pattern=r"\S")]
    capabilities: Annotated[tuple[Annotated[_Unscoped, *_BY_TYPE], ...], *_NONEMPTY]

    def __init__(self, domain: str, capabilities: Sequence[Capability]) -> None:
        object.__setattr__(self, "domain", domain)
        object.__setattr__(self, "type", "for_domain")
        self.__post_init__()
        object.__setattr__(self, "capabilities", freeze_capabilities(capabilities))

    def __post_init__(self) -> None:
        if not isinstance(self.domain, str) or not self.domain.strip():
            raise ValueError(
                f"ForDomain requires a nonempty domain name, got {self.domain!r}"
            )


# The selection a recipe or bundle stores.
Selection = Annotated[
    tuple[Annotated[_Unscoped | ForDomain, *_BY_TYPE], ...],
    *_NONEMPTY,
]


def freeze_capabilities(capabilities: Sequence[Capability]) -> tuple[Capability, ...]:
    """Copy the ordered selection without consuming arbitrary iterables."""
    if not isinstance(capabilities, Sequence) or isinstance(
        capabilities, (str, bytes, bytearray)
    ):
        raise TypeError(
            "capabilities must be an ordered sequence of Capability objects"
        )
    selection = tuple(capabilities)
    for index, declaration in enumerate(selection):
        if not isinstance(declaration, Capability):
            raise TypeError(f"capabilities[{index}] must be a Capability object")
    return selection
