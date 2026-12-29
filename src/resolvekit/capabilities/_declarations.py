"""Immutable public declarations for matching and decisions."""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from numbers import Real
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Literal, Protocol

from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    GetCoreSchemaHandler,
    ValidatorFunctionWrapHandler,
    WrapValidator,
)
from pydantic_core import CoreSchema

if TYPE_CHECKING:
    from resolvekit.core.model.entity import EntityRecord
    from resolvekit.core.model.query import ResolutionContext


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
    """Look up eligible stored codes, names and aliases.

    Weaker candidates are not looked up, so they cannot make an exact match
    ambiguous. With ``min_tier="exact"`` on a call, they can.
    """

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


def _unit_interval(value: float | None, name: str) -> float:
    """Return a number from 0 to 1 as a plain float, or raise ``ValueError``."""
    if (
        isinstance(value, bool)
        or not isinstance(value, Real)
        or not 0 <= value <= 1
        or not math.isfinite(value)
    ):
        raise ValueError(
            f"{name} requires a finite real number in [0, 1], got {value!r}"
        )
    # Normalize numeric subclasses and negative zero for serialization.
    return float(value) or 0.0


@dataclass(frozen=True, slots=True)
class ConfidenceThreshold(Capability):
    """Set the ordinary decision threshold on a target pack's score scale."""

    type: Literal["confidence_threshold"] = field(
        default="confidence_threshold", init=False, repr=False
    )
    value: Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)]

    def __post_init__(self) -> None:
        value = _unit_interval(self.value, "ConfidenceThreshold")
        object.__setattr__(self, "value", value)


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


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _check_matcher(matcher: Matcher | SavedMatcher) -> None:
    """Check the fields that a matcher and its saved form share."""
    if not _is_text(matcher.name):
        raise ValueError(f"Matcher requires a nonempty name, got {matcher.name!r}")
    if matcher.evidence not in ("exact", "inexact"):
        raise ValueError(
            f"Matcher {matcher.name!r} requires evidence 'exact' or 'inexact', "
            f"got {matcher.evidence!r}"
        )
    if matcher.evidence == "exact":
        if matcher.accept_from is not None:
            raise ValueError(
                f"Matcher {matcher.name!r} is exact, so it takes no accept_from"
            )
    else:
        accept_from = _unit_interval(
            matcher.accept_from, f"accept_from of matcher {matcher.name!r}"
        )
        object.__setattr__(matcher, "accept_from", accept_from)
    if type(matcher.batch_size) is not int or matcher.batch_size < 1:
        raise ValueError(
            f"Matcher {matcher.name!r} requires a positive integer batch_size, "
            f"got {matcher.batch_size!r}"
        )
    if matcher.version is not None and not _is_text(matcher.version):
        raise ValueError(f"Matcher {matcher.name!r} requires a nonempty version")


@dataclass(frozen=True, slots=True)
class Question:
    """One text that a :class:`Matcher` is asked about.

    Attributes:
        text: The text, as typed.
        context: The filters and hints of the row, or of the call. Do not change it.
        domains: The domains in which the answer counts.
    """

    text: str
    # A context holds lists and a dictionary, so it has no hash.
    context: ResolutionContext = field(hash=False)
    domains: frozenset[str]


@dataclass(frozen=True, slots=True)
class Reject:
    """The answer of an exact :class:`Matcher` that a text names no entity.

    It counts in the domains of the question. The result is no match, also when
    the text is a stored name or code.
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class Match:
    """One entity that a :class:`Matcher` names for a text.

    Set exactly one of ``id``, ``code`` and ``name``. The resolver looks it up in
    the loaded data.

    Attributes:
        id: The full entity ID, such as ``"country/KEN"``.
        code: A code system and a value, such as ``("iso3", "KEN")``.
        name: A stored name of the entity.
        score: How well the entity fits, from 0 to 1. An inexact matcher sets it
            on every match, and an exact matcher leaves it out. A value outside
            0 to 1 raises, so clip a score that can leave that range, such as a
            cosine similarity.

    Raises:
        ValueError: If not exactly one reference is set, or a value is not valid.
    """

    id: str | None = None
    code: tuple[str, str] | None = None
    name: str | None = None
    score: float | None = None

    def __post_init__(self) -> None:
        given = [
            field
            for field in ("id", "code", "name")
            if getattr(self, field) is not None
        ]
        if len(given) != 1:
            raise ValueError(
                "Match requires exactly one of id, code and name; "
                f"got {', '.join(given) or 'none'}"
            )
        if self.code is None:
            if not _is_text(self.id if self.id is not None else self.name):
                raise ValueError(f"Match requires a nonempty string for {given[0]}")
        elif (
            not isinstance(self.code, tuple)
            or len(self.code) != 2
            or not all(map(_is_text, self.code))
        ):
            raise ValueError(
                "Match requires code to be a pair of nonempty strings, such as "
                f"('iso3', 'KEN'); got {self.code!r}"
            )
        if self.score is not None:
            score = _unit_interval(self.score, "Match score")
            object.__setattr__(self, "score", score)


type MatchFunction = Callable[[list[Question]], Sequence[Sequence[Match] | Reject]]


class Records(Protocol):
    """The loaded records of the domains that a :class:`Matcher` applies to."""

    def names(self) -> Iterator[tuple[str, str]]:
        """Yield every stored name as written, with the ID of its entity."""
        ...

    def entities(self) -> Iterator[EntityRecord]:
        """Yield every entity, with its names, codes and attributes."""
        ...


@dataclass(frozen=True, slots=True)
class FromRecords:
    """Make the function of a :class:`Matcher` from the loaded records.

    Use it for a function that searches an index of the data. The resolver calls
    ``build`` once when it opens, and again for each resolver made from it, because
    the records can differ. Save an index that is slow to build in ``build`` itself.

    Attributes:
        build: Receives the :class:`Records` and returns the function to ask. Read
            the records before it returns.

    Raises:
        TypeError: If ``build`` cannot be called.
    """

    build: Callable[[Records], MatchFunction]

    def __post_init__(self) -> None:
        if not callable(self.build):
            raise TypeError(f"FromRecords requires a function, got {self.build!r}")


@dataclass(frozen=True, slots=True)
class Matcher(Capability):
    """Ask a function which entities a text means.

    The function receives a list of distinct :class:`Question` objects and returns
    a list with one entry for each, in the same order. An entry is a list of
    :class:`Match` objects, which is empty when the function has no opinion, or
    ``Reject()`` from an exact matcher when the text names no entity. The caller
    opens and closes any client the function uses, and sets its timeout.

    An exact matcher is asked about every text. Its answer is the result, unless
    the text is a stored name or code of other entities only, or another exact
    answer differs. The result is then ambiguous. A rejection gives no match, or an
    ambiguous result if another exact matcher names an entity. An inexact matcher
    is asked about texts that exact matching did not find and that no exact matcher
    answered or rejected, and only in calls without ``min_tier``.

    ``bulk()`` asks about all distinct rows first, in batches. ``parse()`` and
    ``parse_bulk()`` ask only about the mentions they find from stored names, and
    ask inexact matchers about those that are still unlinked.

    Attributes:
        name: Identifies the matcher in profiles, results and explanations.
        function: The function to ask, or :class:`FromRecords` to make it from the
            loaded records. Async functions are not supported. The function can be
            called from several threads at once.
        evidence: ``"exact"`` when an answer is certain, or ``"inexact"`` when it
            is a suggestion with a score.
        accept_from: The lowest score at which a suggestion can become the
            result. Required for an inexact matcher, and only valid there.
        batch_size: The most questions to send in one call.
        version: Identifies the model, rules or data behind the function.

    Raises:
        TypeError: If ``function`` cannot be called.
        ValueError: If another argument is not valid.
    """

    type: Literal["matcher"] = field(default="matcher", init=False, repr=False)
    name: str
    function: MatchFunction | FromRecords
    evidence: Literal["exact", "inexact"] = field(kw_only=True)
    accept_from: float | None = field(default=None, kw_only=True)
    batch_size: int = field(default=256, kw_only=True)
    version: str | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        _check_matcher(self)
        if not isinstance(self.function, FromRecords) and not callable(self.function):
            raise TypeError(f"Matcher {self.name!r} requires a function")


@dataclass(frozen=True, slots=True, kw_only=True)
class SavedMatcher(Capability):
    """A :class:`Matcher` as a recipe or bundle stores it, without its function."""

    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid",
        revalidate_instances="always",
        # Only an inexact matcher has a threshold.
        json_schema_extra={
            "if": {"properties": {"evidence": {"const": "exact"}}},
            "then": {"properties": {"accept_from": {"type": "null"}}},
            "else": {
                "properties": {"accept_from": {"type": "number"}},
                "required": ["accept_from"],
            },
        },
    )

    type: Literal["matcher"] = field(default="matcher", init=False, repr=False)
    name: Annotated[str, Field(strict=True, pattern=r"\S")]
    evidence: Literal["exact", "inexact"]
    accept_from: (
        Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)] | None
    ) = None
    batch_size: Annotated[int, Field(strict=True, ge=1)] = 256
    version: Annotated[str, Field(strict=True, pattern=r"\S")] | None = None

    def __post_init__(self) -> None:
        _check_matcher(self)


def _saved_form(value: object) -> object:
    if type(value) is not Matcher:
        return value
    return SavedMatcher(
        name=value.name,
        evidence=value.evidence,
        accept_from=value.accept_from,
        batch_size=value.batch_size,
        version=value.version,
    )


def _without_version(value: object) -> object:
    """Read a declaration of the first saved form, which had a version in each."""
    if not isinstance(value, Mapping):
        return value
    if value.get("type") == "source":
        raise ValueError(
            "this selection was saved with a SourceCapability, which no longer "
            "exists. Use a Matcher, or a CandidateSource in a domain pack"
        )
    version = value.get("version")
    # The version of a matcher belongs to the matcher, and True is not a version.
    if value.get("type") == "matcher" or type(version) is not int or version != 1:
        return value
    return {key: item for key, item in value.items() if key != "version"}


# The last validator listed runs first.
_BY_TYPE = (
    Field(discriminator="type"),
    WrapValidator(_reject_subclass),
    BeforeValidator(_saved_form),
    BeforeValidator(_without_version),
)

_Unscoped = (
    ExactMatching
    | FullTextSearch
    | FuzzyMatching
    | DefaultMatching
    | ConfidenceThreshold
    | PreferTypes
    | SavedMatcher
)


@dataclass(frozen=True, slots=True, init=False)
class ForDomain(Capability):
    """Declare capabilities for a single active domain.

    For that domain, matching methods declared here replace all unscoped ones. A
    ``ConfidenceThreshold`` or ``PreferTypes`` replaces the unscoped one. A
    ``Matcher`` is added to the unscoped ones. The position of ``ForDomain`` in
    the selection has no effect on this.

    Attributes:
        domain: The active domain, such as ``"geo"`` or ``"org"``.
        capabilities: The declarations for it. ``ForDomain`` cannot be nested.
    """

    type: Literal["for_domain"] = field(default="for_domain", init=False, repr=False)
    domain: Annotated[str, Field(strict=True, pattern=r"\S")]
    capabilities: Annotated[
        tuple[Annotated[_Unscoped, *_BY_TYPE], ...],
        *_NONEMPTY,
    ]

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
