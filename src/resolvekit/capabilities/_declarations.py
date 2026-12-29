"""Immutable public declarations for matching and decisions."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from numbers import Real
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, Protocol

from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    GetCoreSchemaHandler,
    PydanticUserError,
    TypeAdapter,
    ValidatorFunctionWrapHandler,
    WrapValidator,
)
from pydantic_core import CoreSchema

# typing.get_type_hints(Question) reads this name.
from resolvekit.core.model.entity import EntityRecord
from resolvekit.core.model.query import ResolutionContext
from resolvekit.core.model.result import CandidateSummary

_logger = logging.getLogger(__name__)


class Capability:
    """Something a resolver does when it matches a text.

    The built-in capabilities are declarations that the resolver compiles. To write
    your own, subclass this class and override :meth:`match`, :meth:`search`,
    :meth:`rerank`, or several of them. Make a subclass with settings a frozen
    dataclass. Its fields are the settings, which a recipe saves and
    ``Resolver.profile`` shows.

    A method receives one question. ``None`` means that you have no opinion. To
    answer many questions with one request, override the ``_bulk`` form instead. It
    receives distinct questions, at most ``batch_size`` at a time, and returns a
    dictionary from a question to its answer. Several threads can call a method at
    the same time.

    A method never gains an argument. New information arrives as a field of
    :class:`Question` or :class:`Catalogue`, and new behaviour as a method with a
    default. Start the names of your own helpers with an underscore, so that a later
    method of this class cannot clash with them.

    Attributes:
        name: Identifies the capability in results, profiles and saved files. The
            default is the name of the class. Set it on a published class, because a
            recipe finds the class by this name.
        version: Identifies the code, model or remote data behind the answers.
            ``fingerprint()``, ``snapshot()`` and a bundle need it.
        batch_size: The most questions to send to a ``_bulk`` method in one call.
        hint_keys: The keys of ``context={"hints": {...}}`` that the capability
            reads. A call with any other hint raises. Several capabilities can read
            one key, and all of them get the same value.
    """

    __slots__ = ()
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid", revalidate_instances="always"
    )

    name: str
    version: str | None = None
    batch_size: int = 256
    hint_keys: frozenset[str] = frozenset()
    overrides_stored: bool = False

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        # A class can also declare the name as a setting of each object.
        if "name" not in cls.__dict__ and "name" not in cls.__annotations__:
            cls.name = cls.__name__

    def open(self, catalogue: Catalogue, /) -> AbstractContextManager[Capability]:
        """Prepare for one resolver, and return what it asks while it is open.

        The default returns the capability itself. Override it with a
        ``@contextmanager`` method to load a model, build an index or connect to a
        service. Yield a capability that holds the result.

        The resolver enters it once, before the resolver is returned to the caller,
        also with ``warm=False``. It leaves it after the last running call when the
        resolver closes, in reverse order of the selection. ``variant()``,
        ``augment()`` and a snapshot open a new resolver, which calls ``open()``
        again. An error here stops the resolver from opening.

        The resolver closes only what ``open()`` opens. An object passed as a field
        belongs to the caller.
        """
        return nullcontext(self)

    def match(self, question: Question, /) -> Match | Reject | Fail | None:
        """Say for certain which entity the text names.

        The resolver asks about every text. An answer beats an inexact built-in
        match. If the text is also a stored name or code of another entity, the
        result is ambiguous, unless the answer ``overrides``.
        """
        return None

    def search(self, question: Question, /) -> Sequence[Candidate] | Fail | None:
        """Find entities that the text may mean.

        The resolver asks about the texts that are no stored name or code and that
        no :meth:`match` settled.
        """
        return None

    def rerank(
        self, question: Question, /
    ) -> Sequence[Candidate] | Reject | Fail | None:
        """Judge the candidates that the matching found.

        The resolver asks about the texts that have candidates and that no stored
        name, code or :meth:`match` settles. ``question.candidates`` holds them. An
        accepted candidate replaces the result so far. ``Reject()`` says that none
        of the candidates is right.
        """
        return None

    def match_bulk(
        self, questions: Sequence[Question], /
    ) -> Mapping[Question, Match | Reject | Fail | None]:
        """Answer many questions at once. The default calls :meth:`match` for each."""
        return _each(self.match, questions)

    def search_bulk(
        self, questions: Sequence[Question], /
    ) -> Mapping[Question, Sequence[Candidate] | Fail | None]:
        """Answer many questions at once. The default calls :meth:`search` for each."""
        return _each(self.search, questions)

    def rerank_bulk(
        self, questions: Sequence[Question], /
    ) -> Mapping[Question, Sequence[Candidate] | Reject | Fail | None]:
        """Answer many questions at once. The default calls :meth:`rerank` for each."""
        return _each(self.rerank, questions)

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


def _each[T](
    method: Callable[[Question], T], questions: Sequence[Question]
) -> dict[Question, T | Fail]:
    """Answer the questions one by one. An exception fails only its own question."""
    answers: dict[Question, T | Fail] = {}
    for question in questions:
        try:
            answers[question] = method(question)
        except Exception as error:  # The method is the user's code.
            _logger.warning("A capability failed on one text", exc_info=True)
            answers[question] = Fail(type(error).__name__)
    return answers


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
    """One text that a capability is asked about.

    Attributes:
        text: The text, as typed.
        context: The filters and hints of the row, or of the call. Do not change it.
        domains: The domains in which the answer counts.
        candidates: What the matching found, best first. Empty outside
            :meth:`Capability.rerank`.
    """

    text: str
    context: ResolutionContext = field(default_factory=ResolutionContext)
    domains: frozenset[str] = frozenset()
    candidates: tuple[CandidateSummary, ...] = field(default=(), compare=False)

    def __hash__(self) -> int:
        # The context has no hash of its own. One text in many contexts must not
        # give one hash, because answers are dictionaries of questions.
        return hash((self.text, self.context._cache_key(), self.domains))


@dataclass(frozen=True, slots=True)
class Reject:
    """The answer that a text names no entity.

    It counts in the domains of the question. The result is no match, also when
    the text is a stored name or code.

    Attributes:
        reason: Why, for the person who reads the result. ``explain()``, the error
            message and the review file show it.
    """

    reason: str = ""


@dataclass(frozen=True, slots=True)
class Fail:
    """The answer that one question could not be answered.

    The result of that text is an error, and the other questions of the batch keep
    their answers. An exception fails every question of the batch instead.

    Attributes:
        reason: What went wrong. ``explain()`` and the error message show it.
    """

    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Match:
    """One entity that a text certainly names.

    Set exactly one of ``id``, ``code`` and ``name``. The resolver looks it up in
    the loaded data.

    Attributes:
        id: The full entity ID, such as ``"country/KEN"``.
        code: A code system and a value, such as ``("iso3", "KEN")``.
        name: A stored name of the entity.
        overrides: Whether the answer wins when the text is a stored name or code of
            another entity. Use it for reviewed answers.
        score: Internal to the prototype. ``Matcher`` still uses it.

    Raises:
        ValueError: If not exactly one reference is set, or a value is not valid.
    """

    id: str | None = None
    code: tuple[str, str] | None = None
    name: str | None = None
    score: float | None = None
    overrides: bool = False
    _accept: bool | None = field(default=None, repr=False)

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


@dataclass(frozen=True, slots=True, kw_only=True)
class Candidate:
    """One entity that a text may mean, with a score.

    Set exactly one of ``id``, ``code`` and ``name``.

    Attributes:
        id: The full entity ID, such as ``"country/KEN"``.
        code: A code system and a value, such as ``("iso3", "KEN")``.
        name: A stored name of the entity.
        score: How well the entity fits, from 0 to 1. A value outside raises, so clip
            a score that can leave that range, such as a cosine similarity.
        accept: Whether the entity is good enough to be the result. By default it is
            only listed among the candidates. Two accepted entities for one text
            make the result ambiguous.
    """

    id: str | None = None
    code: tuple[str, str] | None = None
    name: str | None = None
    score: float
    accept: bool = False

    def __post_init__(self) -> None:
        # The checks are those of a match, plus a score that must be there.
        checked = Match(id=self.id, code=self.code, name=self.name)
        object.__setattr__(self, "code", checked.code)
        score = _unit_interval(self.score, "Candidate score")
        object.__setattr__(self, "score", score)


class Catalogue(Protocol):
    """The loaded records, as :meth:`Capability.open` sees them.

    The resolver supplies it. It covers the domains in which the capability counts,
    and it stays usable until the resolver closes.
    """

    @property
    def domains(self) -> frozenset[str]:
        """The domains in which the answers of the capability count."""
        ...

    def cache_dir(self, *depends_on: str) -> Path:
        """Return a directory that keeps files between opens.

        It differs for each name and version of the capability, for each set of
        domains, and when the loaded data changes. Several processes can use it at
        the same time: write a file under a temporary name, then rename it.
        Nothing deletes old files.

        Args:
            *depends_on: Every setting that changes what you save, such as the name
                of a model. Leave out the others, such as a threshold, so that a
                change of them does not build the files again.
        """
        ...

    def names(self) -> Iterator[tuple[str, str]]:
        """Iterate over ``(name, entity_id)``. An entity has a pair for each name."""
        ...

    def entities(self) -> Iterator[EntityRecord]:
        """Iterate over the records, with their types, codes and attributes."""
        ...

    def get(self, entity_ids: Iterable[str], /) -> Mapping[str, EntityRecord]:
        """Return the records with these IDs. An unknown ID is left out."""
        ...

    def allowed(
        self, question: Question, entity_ids: Iterable[str], /
    ) -> frozenset[str]:
        """Return the entities that pass the filters of the question.

        The resolver applies the filters to every answer in any case. Call this when
        a search has to skip the others before it picks the best.
        """
        ...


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
    is asked about texts that exact matching did not find and for which no exact
    matcher named an entity, in the domains where none rejected the text, and only
    in calls without ``min_tier``.

    ``bulk()`` asks about all distinct rows first, in batches. ``parse()`` and
    ``parse_bulk()`` ask only about the mentions they find from stored names, and
    ask inexact matchers about those that are still unlinked.

    Attributes:
        name: Identifies the matcher in profiles, results and explanations.
        function: The function to ask. Async functions are not supported.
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
    function: Callable[[list[Question]], Sequence[Sequence[Match] | Reject]]
    evidence: Literal["exact", "inexact"] = field(kw_only=True)
    accept_from: float | None = field(default=None, kw_only=True)
    batch_size: int = field(default=256, kw_only=True)
    version: str | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        _check_matcher(self)
        if not callable(self.function):
            raise TypeError(f"Matcher {self.name!r} requires a function")


@dataclass(frozen=True, slots=True, kw_only=True)
class Ask:
    """One method of an open capability, in the shape of a ``Matcher``. Internal."""

    name: str
    function: Callable[[list[Question]], Sequence[Sequence[Match] | Reject | Fail]]
    evidence: Literal["exact", "inexact", "rerank"]
    batch_size: int
    version: str | None
    accept_from: float | None = None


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


@dataclass(frozen=True, slots=True, kw_only=True)
class SavedCapability(Capability):
    """A custom capability as a recipe or bundle stores it, without its class."""

    type: Literal["custom"] = field(default="custom", init=False, repr=False)
    name: Annotated[str, Field(strict=True, pattern=r"\S")]
    version: Annotated[str, Field(strict=True, pattern=r"\S")] | None = None
    settings: dict[str, Any] = field(default_factory=dict)


def is_custom(value: object) -> bool:
    """Whether *value* is a capability that is not built in."""
    return isinstance(value, Capability) and type(value) not in BUILT_IN


def settings_of(capability: Capability) -> dict[str, Any]:
    """Return the settings of a custom capability as JSON values.

    Raises:
        ValueError: If a setting is a live object, or the class is not a dataclass.
    """
    fields = getattr(type(capability), "__dataclass_fields__", {})
    if loose := sorted(getattr(capability, "__dict__", {}).keys() - fields.keys()):
        raise ValueError(
            f"Capability {capability.name!r} cannot be saved: {', '.join(loose)} is not "
            "a field of a frozen dataclass"
        )
    if not fields:
        return {}
    settings = {name: getattr(capability, name) for name in fields if name != "version"}
    try:
        return TypeAdapter(type(capability)).dump_python(
            capability, mode="json", include=set(settings), warnings="error"
        )
    except PydanticUserError as error:
        raise ValueError(
            f"Capability {capability.name!r} cannot be saved, because a field holds a "
            "live object. Give it settings, and create the object in open()"
        ) from error


def _saved_form(value: object) -> object:
    if type(value) is Capability:
        raise ValueError("Capability is a base class. Pass an object of a subclass")
    if isinstance(value, Capability) and is_custom(value):
        return SavedCapability(
            name=value.name, version=value.version, settings=settings_of(value)
        )
    if type(value) is not Matcher:
        return value
    return SavedMatcher(
        name=value.name,
        evidence=value.evidence,
        accept_from=value.accept_from,
        batch_size=value.batch_size,
        version=value.version,
    )


# The last validator listed runs first.
_BY_TYPE = (
    Field(discriminator="type"),
    WrapValidator(_reject_subclass),
    BeforeValidator(_saved_form),
)

_Unscoped = (
    ExactMatching
    | FullTextSearch
    | FuzzyMatching
    | DefaultMatching
    | ConfidenceThreshold
    | PreferTypes
    | SavedMatcher
    | SavedCapability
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


BUILT_IN: frozenset[type] = frozenset(
    {
        ExactMatching,
        FullTextSearch,
        FuzzyMatching,
        DefaultMatching,
        ConfidenceThreshold,
        PreferTypes,
        Matcher,
        SavedMatcher,
        SavedCapability,
        ForDomain,
    }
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
