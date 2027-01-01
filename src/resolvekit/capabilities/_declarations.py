"""Immutable public declarations for matching and decisions."""

from __future__ import annotations

import json
import math
from collections.abc import (
    Callable,
    Collection,
    Hashable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
    Set,
)
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field, fields, is_dataclass
from inspect import signature
from numbers import Real
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, Protocol

from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    GetCoreSchemaHandler,
    PlainSerializer,
    PydanticUserError,
    RootModel,
    TypeAdapter,
    ValidatorFunctionWrapHandler,
    WrapValidator,
)
from pydantic_core import CoreSchema, PydanticSerializationError

from resolvekit._core.entity_types import check_entity_types

# typing.get_type_hints(Question) reads this name.
from resolvekit._core.model.entity import EntityRecord
from resolvekit._core.model.query import PackScopes, ResolutionContext, _plain
from resolvekit._core.model.result import CandidateSummary, MatchTier


class Capability:
    """Something a resolver does when it matches a text.

    The built-in capabilities are declarations that the resolver compiles. To write
    your own, subclass this class and override one or more of :meth:`match`,
    :meth:`search` and :meth:`rerank`. Make a subclass with settings a frozen
    dataclass. Its fields are the settings, which a recipe saves and
    ``Resolver.profile`` shows.

    A method receives one question. ``None`` means that you have no opinion. To
    answer many questions with one request, override the ``_bulk`` form instead. It
    receives distinct questions, at most ``batch_size`` at a time, and returns a
    dictionary from a question to its answer. Do not define both forms of a method in
    one class, because opening it raises ``TypeError``. Several threads can call a
    method at the same time.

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
        candidate_limit: The most candidates that :meth:`rerank` receives for one
            question. Exact matches do not count towards it and are never cut. The
            candidates after the limit stay behind the others, or are taken out
            if :meth:`rerank` takes any out.
        hint_keys: The keys of ``context={"hints": {...}}`` that the capability
            reads. A call with any other hint raises. Several capabilities can read
            one key, and all of them get the same value.
        overrides_stored: Whether the answers of :meth:`match` win over stored names
            and over capabilities that do not set it. Such a class is also asked about
            blocklisted texts and about codes given with ``from_system=``. Set it only
            for answers that a person has checked.
    """

    __slots__ = ()
    __pydantic_config__: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid", revalidate_instances="always"
    )

    name: str
    version: str | None = None
    batch_size: int = 256
    candidate_limit: int = 100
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

        The resolver asks about every text, except blocklisted ones and codes given
        with ``from_system=``. An answer beats an inexact built-in match. If the text
        is also a stored name or code of another entity, the result is ambiguous,
        unless the class sets ``overrides_stored``.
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
    ) -> Iterable[float | None] | Match | Reject | Fail | None:
        """Order the candidates that were found, or choose among them.

        ``question.candidates`` holds them. Return one of these:

        - A score for each candidate, in the same order. The highest score comes
          first, and equal scores change nothing. ``None`` in place of a score takes
          the candidate out. A score moves a candidate only among those that match
          the text equally well.
        - ``Match(id=...)`` with the ID of the candidate that is the answer.
        - ``Reject(reason)`` if none of the candidates is the answer.
        - ``None`` if you have no opinion.

        ``suggest()`` asks about every text. ``resolve()``, ``bulk()`` and ``parse()``
        ask about a text for which something was found, and which no stored name, no
        stored code and no :meth:`match` settles. All rerankers run, in the order of
        the selection. Each receives what the one before it left.
        """
        return None

    def match_bulk(
        self, questions: Sequence[Question], /
    ) -> Mapping[Question, Match | Reject | Fail | None]:
        """Answer many questions at once. The default calls :meth:`match` for each."""
        return _each("match", self.match, questions)

    def search_bulk(
        self, questions: Sequence[Question], /
    ) -> Mapping[Question, Sequence[Candidate] | Fail | None]:
        """Answer many questions at once. The default calls :meth:`search` for each."""
        return _each("search", self.search, questions)

    def rerank_bulk(
        self, questions: Sequence[Question], /
    ) -> Mapping[Question, Iterable[float | None] | Match | Reject | Fail | None]:
        """Answer many questions at once. The default calls :meth:`rerank` for each."""
        return _each("rerank", self.rerank, questions)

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


def signature_fault(name: str, method: Callable[..., object]) -> str | None:
    """Say why a method cannot be called with one argument, or return None."""
    try:
        signature(method).bind(None)
    except TypeError as error:
        return (
            f"{name}() must take one argument after self, and no other that is "
            f"required: {error}"
        )
    except ValueError:  # Python cannot read the signature of every callable.
        pass
    return None


def _each[T](
    name: str, method: Callable[[Question], T], questions: Sequence[Question]
) -> dict[Question, T | Fail]:
    """Answer the questions one by one. An exception fails only its own question."""
    answers: dict[Question, T | Fail] = {}
    for question in questions:
        try:
            answers[question] = method(question)
        except Exception as error:  # The method is the user's code.
            fault = signature_fault(name, method)
            answers[question] = Raised(fault or type(error).__name__, error)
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


def _unit_interval(value: float, name: str) -> float:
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
        types = tuple(sorted(check_entity_types(self.types, argument="PreferTypes")))
        object.__setattr__(self, "types", types)


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


@dataclass(frozen=True, slots=True)
class Question:
    """One text that a capability is asked about.

    Attributes:
        text: The text to match, as typed.
        context: The filters and hints of the row, or of the call. Do not change it.
        domains: The domains in which the answer counts. With ``domain="org"``, or the
            type ``"org"``, ``geo`` is one of them for its bodies with member countries,
            such as the UN. An answer that names a place then counts as no opinion, and
            :meth:`Catalogue.allowed` leaves the places out.
        from_system: The code system that the caller says the text is from, or None.
            Only a class with ``overrides_stored`` is asked about such a text.
        candidates: What was found for the text. Those that may be the answer come
            first. Only :meth:`Capability.rerank` receives candidates.
        answer: The one of ``candidates`` that is the answer so far, or None if the
            text has no single answer.
        is_prefix: Whether the text may be half typed, because it comes from
            ``suggest()``.
    """

    text: str
    context: ResolutionContext = field(default_factory=ResolutionContext)
    domains: frozenset[str] = frozenset()
    from_system: str | None = None
    candidates: tuple[CandidateSummary, ...] = ()
    answer: CandidateSummary | None = None
    is_prefix: bool = False
    # What the call searches in each domain. Catalogue.allowed() reads it. The context
    # does not hold it, because an author can use that in a call of their own.
    _scopes: PackScopes | None = field(default=None, repr=False)

    @property
    def exact_matches(self) -> tuple[CandidateSummary, ...]:
        """The candidates that have the text as a full name or a code, best first.

        Case, accents and punctuation do not count.
        """
        from resolvekit._core.util.name_forms import plain_text
        from resolvekit._core.util.normalization import match_text

        text = match_text(plain_text(self.text))
        return tuple(
            candidate
            for candidate in self.candidates
            if candidate.match_tier is MatchTier.EXACT_NAME
            or match_text(candidate.matched_name or "") == text
        )

    def _key(self) -> tuple[Hashable, ...]:
        """Return what makes a question distinct."""
        # The context has no hash of its own.
        key = self.text, self.context._cache_key(), self.domains, self.from_system
        if not self.candidates:
            return key
        found = tuple((c.entity_id, c.match_tier, c.score) for c in self.candidates)
        answer = None if self.answer is None else self.answer.entity_id
        return (*key, found, answer, self.is_prefix)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Question) and self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())


@dataclass(frozen=True, slots=True)
class Reject:
    """The answer that a text names no entity.

    It counts in the domains of the question. The result is no match, also when
    the text is a stored name or code. From :meth:`Capability.rerank`, it says that
    none of the candidates is the answer.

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


@dataclass(frozen=True, slots=True)
class NoOpinion:
    """What ``Corrections`` returns instead of None to say why it gives no answer.

    Attributes:
        reason: The reason, which ``explain()`` shows.
    """

    reason: str

    def __bool__(self) -> bool:
        """Count as no answer, as None does."""
        return False


@dataclass(frozen=True, slots=True)
class Raised(Fail):
    """What the default ``_bulk`` methods return for a question that raised.

    Attributes:
        error: What the author's method raised, for the log.
    """

    error: Exception


@dataclass(frozen=True, slots=True, kw_only=True)
class Match:
    """One entity that a text certainly names.

    :meth:`Capability.rerank` returns it with the ID of one of its candidates.

    Set exactly one of ``id``, ``code`` and ``name``. The resolver looks it up in
    the loaded data.

    Attributes:
        id: The full entity ID, such as ``"country/KEN"``.
        code: A code system and a value, such as ``("iso3", "KEN")``.
        name: A stored name of the entity.
        reason: Why, for the person who reads the result. ``explain()`` shows it.

    Raises:
        ValueError: If not exactly one reference is set, or a value is not valid.
    """

    id: str | None = None
    code: tuple[str, str] | None = None
    name: str | None = None
    reason: str = ""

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
        Match(id=self.id, code=self.code, name=self.name)  # The same checks.
        score = _unit_interval(self.score, "Candidate score")
        object.__setattr__(self, "score", score)
        # The text "false" would count as true. NumPy has booleans of its own.
        accept = _plain(self.accept)
        if not isinstance(accept, bool):
            raise ValueError(
                f"Candidate accept requires True or False, got {self.accept!r}"
            )
        object.__setattr__(self, "accept", accept)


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

    def allowed(self, question: Question, /) -> frozenset[str] | None:
        """Return the IDs that an answer can name, or None if it can name every one.

        They pass the filters of the question and belong to the domains of the call.
        The resolver applies the filters to every answer in any case. Call this when
        a search has to skip the other entities before it picks the best. Questions
        with equal filters share the work.
        """
        ...


_HintKey = Annotated[str, Field(strict=True, pattern=r"\S")]


@dataclass(frozen=True, slots=True, kw_only=True)
class SavedCapability(Capability):
    """A custom capability as a recipe or bundle stores it, without its class.

    Attributes:
        name: The name of the class. An object that sets its own name has that one
            in its settings.
        settings: The fields that the constructor takes, as JSON values.
    """

    type: Literal["custom"] = field(default="custom", init=False, repr=False)
    name: Annotated[str, Field(strict=True, pattern=r"\S")]
    version: Annotated[str, Field(strict=True, pattern=r"\S")] | None = None
    # Sorted, so that equal selections have equal files.
    hint_keys: Annotated[
        frozenset[_HintKey], PlainSerializer(sorted, return_type=list[_HintKey])
    ] = frozenset()
    overrides_stored: Annotated[bool, Field(strict=True)] = False
    candidate_limit: Annotated[int, Field(strict=True, ge=1)] = 100
    settings: dict[str, Any] = field(default_factory=dict)


def class_name(kind: type[Capability]) -> str:
    """Return the name by which a saved selection finds a class."""
    # A class whose objects each set a name may have no name of its own.
    return getattr(kind, "name", kind.__name__)


def is_custom(value: object) -> bool:
    """Whether *value* is a capability that is not built in."""
    return isinstance(value, Capability) and type(value) not in BUILT_IN


def settings_of(capability: Capability) -> dict[str, Any]:
    """Return the settings of a custom capability as JSON values.

    These are the fields that the constructor takes. Equal settings give equal values
    in every process.

    Raises:
        ValueError: If a setting is a live object or a number that JSON does not have,
            or the class is not a dataclass.
    """
    kind = type(capability)
    held = {one.name: one for one in fields(kind)} if is_dataclass(kind) else {}
    if loose := sorted(getattr(capability, "__dict__", {}).keys() - held.keys()):
        raise ValueError(
            f"Capability {capability.name!r} cannot be saved: {', '.join(loose)} is not "
            "a field of a frozen dataclass"
        )
    # The object does not keep the value of an InitVar.
    not_held = getattr(kind, "__dataclass_fields__", {}).keys() - held.keys()
    if passed := sorted(not_held & signature(kind).parameters.keys()):
        raise ValueError(
            f"Capability {capability.name!r} cannot be saved, because "
            f"{', '.join(passed)} is an InitVar. Make it a field"
        )
    if not held:
        return {}
    try:
        saved = TypeAdapter(kind).dump_python(
            capability,
            mode="json",
            exclude=_computed(capability),
            warnings="error",
        )
    except (PydanticUserError, PydanticSerializationError) as error:
        raise ValueError(
            f"Capability {capability.name!r} cannot be saved, because a field holds a "
            f"live object or a value of another type than it declares: {error}. Create "
            "live objects in open()"
        ) from error
    return _canonical(capability, saved, capability.name)


def _computed(value: object) -> set[str]:
    """Return the fields of a dataclass object that cannot be passed to open it again.

    The schema of a capability takes ``type``, although its constructor does not.
    """
    if not is_dataclass(value) or isinstance(value, type):
        return set()
    names = {one.name for one in fields(value) if not one.init}
    return names - {"type"} if isinstance(value, Capability) else names


def _canonical(value: object, saved: Any, path: str) -> Any:
    """Return *saved*, the JSON form of *value*, in a form that can be read again.

    Sets are sorted, because their order differs between processes.

    Raises:
        ValueError: If *value* holds an infinite number or NaN, which JSON lacks, or a
            dataclass with a saved field that its constructor does not take.
    """
    # An author can choose to save such a number as text.
    if (
        isinstance(value, float)
        and not math.isfinite(value)
        and not isinstance(saved, str)
    ):
        raise ValueError(
            f"Capability setting {path} cannot be saved, because {value!r} is not a "
            "finite number"
        )
    if isinstance(value, RootModel):
        return _canonical(value.root, saved, path)
    if isinstance(saved, dict):
        # Such a field can tell two classes apart, so it cannot be left out either.
        if refused := sorted(_computed(value) & saved.keys()):
            raise ValueError(
                f"Capability setting {path} cannot be saved, because the constructor of "
                f"{type(value).__name__} does not take {', '.join(refused)}"
            )
        # JSON keys are text, so the values are paired by their order.
        held = (
            value.values()
            if isinstance(value, Mapping)
            else [getattr(value, name, None) for name in saved]
        )
        return {
            name: _canonical(one, inner, f"{path}.{name}")
            for (name, inner), one in _paired(saved.items(), held)
        }
    if isinstance(saved, list):
        held = value if isinstance(value, Collection) else ()
        items = [_canonical(one, inner, path) for inner, one in _paired(saved, held)]
        if isinstance(value, Set):
            items.sort(key=lambda item: json.dumps(item, sort_keys=True))
        return items
    return saved


def _paired(
    saved: Collection[Any], held: Collection[object]
) -> Iterable[tuple[Any, object]]:
    """Pair each saved item with what it stands for, or None if that is unknown."""
    if len(saved) != len(held):  # A serializer of the author changed the items.
        return ((item, None) for item in saved)
    return zip(saved, held, strict=True)


def check_class_names(capabilities: Iterable[object]) -> None:
    """Refuse different classes with one name, which a saved file could not tell apart.

    Raises:
        ValueError: If two custom capabilities have different classes with one name.
    """
    by_name: dict[str, type[Capability]] = {}
    for declared in capabilities:
        scoped = declared.capabilities if isinstance(declared, ForDomain) else ()
        for one in scoped or (declared,):
            if not isinstance(one, Capability) or not is_custom(one):
                continue
            kind = type(one)
            if by_name.setdefault(class_name(kind), kind) is not kind:
                raise ValueError(
                    f"Two capabilities have different classes named "
                    f"{class_name(kind)!r}, so they cannot be saved. Rename one class"
                )


def _saved_form(value: object) -> object:
    if type(value) is Capability:
        raise ValueError("Capability is a base class. Pass an object of a subclass")
    if isinstance(value, Capability) and is_custom(value):
        return SavedCapability(
            name=class_name(type(value)),
            version=value.version,
            hint_keys=frozenset(value.hint_keys),
            overrides_stored=value.overrides_stored,
            candidate_limit=value.candidate_limit,
            settings=settings_of(value),
        )
    return value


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
    | PreferTypes
    | SavedCapability
)


@dataclass(frozen=True, slots=True, init=False)
class ForDomain(Capability):
    """Declare capabilities for a single active domain.

    For that domain, matching methods declared here replace all unscoped ones. A
    ``PreferTypes`` replaces the unscoped one. A capability of your own is added to
    the unscoped ones. The position of ``ForDomain`` in the selection has no effect on
    this.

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
        PreferTypes,
        SavedCapability,
        ForDomain,
    }
)


def _with_distinct_classes(value: object) -> object:
    if isinstance(value, Sequence):
        check_class_names(value)
    return value


# The selection a recipe or bundle stores.
Selection = Annotated[
    tuple[Annotated[_Unscoped | ForDomain, *_BY_TYPE], ...],
    *_NONEMPTY,
    BeforeValidator(_with_distinct_classes),
]


def freeze_capabilities(capabilities: Sequence[Capability]) -> tuple[Capability, ...]:
    """Copy the ordered selection without consuming arbitrary iterables."""
    if not isinstance(capabilities, Sequence) or isinstance(
        capabilities, (str, bytes, bytearray)
    ):
        raise TypeError(
            "capabilities must be a list of Capability objects, such as "
            f"[DefaultMatching()] for the default matching; got {capabilities!r}"
        )
    selection = tuple(capabilities)
    for index, declaration in enumerate(selection):
        if not isinstance(declaration, Capability):
            raise TypeError(f"capabilities[{index}] must be a Capability object")
    return selection
