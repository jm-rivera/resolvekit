"""Domain pack registry for managing available packs."""

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from resolvekit._core.engine import CodeOwner, CodeQuery, Constraint
    from resolvekit._core.linking import Normalizer
    from resolvekit._core.model import EntityRecord
    from resolvekit._core.model.query import ResolutionContext
    from resolvekit._core.util.normalization import NormalizationProfile
    from resolvekit.calibration.models import Calibrator


class RoutingHints(BaseModel):
    """The entity types that a pack holds, for choosing the packs to search."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    type_prefixes: list[str] = Field(default_factory=list)
    holds_other_types: bool = Field(
        default=False,
        description=(
            "Whether the pack accepts records of any entity type, so that "
            "type_prefixes does not list all it can hold."
        ),
    )
    types_of_other_domains: Mapping[str, frozenset[str]] = Field(
        default_factory=dict,
        description=(
            "Types of this pack whose entities also belong to another domain, by the "
            "name of that domain. A call that names the domain, or its name as a "
            "type, finds them too."
        ),
    )


@dataclass(frozen=True, slots=True)
class ParsePolicy:
    """Optional pack behaviour for parsing. A missing scope includes every name.

    The scope callback can return None for all names or an empty set for none.
    Each distinct scope builds its own name index. The parser keeps a few per
    store and rebuilds older ones, so return one of a small fixed set of scopes.
    The resolver's configured normalizer takes precedence over the fallback profile.
    """

    profile: "NormalizationProfile"
    index_prefixes: Callable[[frozenset[str] | None], frozenset[str] | None] | None = (
        None
    )
    blocks_short_input: Callable[[str, "ResolutionContext"], bool] | None = None
    compatible_types: Callable[[str], frozenset[str]] | None = None
    # Entity types whose misspelt names parse(correct_spelling=True) looks for.
    # List only types with few names: in a large set most words are close to one.
    spelling_types: frozenset[str] = frozenset()
    # Other types whose misspelt names must not be read as one of the above:
    # "Northern Irelnd" is a region, so its last word is not Ireland. An abbreviation
    # that stands for names of both kinds means the first: "S. Africa".
    spelling_rivals: frozenset[str] = frozenset()
    # Entity types that are countries. Their name before the Chinese or Japanese word for
    # language is the name of a language: "中国语" is Chinese. A name of one Arabic word is
    # found without its hamza only for them, because many towns have an ordinary word.
    country_types: frozenset[str] = frozenset()
    # Entity types of places smaller than a country. Such a place is read together with
    # the area behind it: "Montréal, QC".
    place_types: frozenset[str] = frozenset()
    # Entity types whose links are dropped from the output.
    excluded_types: frozenset[str] = frozenset()
    # The code systems whose codes are found where a text shows a code: "France (FR)".
    code_systems: tuple[str, ...] = ()
    # Whether a name in up to three capitals is a code of the entity. It then links
    # only where the text shows a code. None if every name can link.
    reads_as_code: Callable[[str, "EntityRecord"], bool] | None = None
    # Whether a name with these owners is a common word when the match is ambiguous
    # among these candidates: "ministry of health". It is then no mention.
    is_common_name: Callable[[Collection[str], Collection[str]], bool] | None = None
    # Whether a text is sooner an acronym than the name, stored in lower case, of an
    # entity of this type: "SWIFT" for the town. It is then no mention.
    is_sooner_acronym: Callable[[str, str], bool] | None = None
    # Whether a text is sooner a word or a number than the name of these entities, which
    # the second argument reads: "Tower" for the town. It is then a mention only if the
    # text says where it is.
    is_ordinary_word: (
        Callable[[str, Callable[[], Iterable["EntityRecord"]]], bool] | None
    ) = None
    # Settles overlapping links of two packs with the same score. The lower wins.
    tie_rank: int = 99


@dataclass(frozen=True, slots=True)
class RecordRules:
    """How a pack stores and links the user's records of its domain.

    A pack declares them as the class attribute ``record_rules``, which a subclass
    inherits. A pack without the attribute has the rules of the built-in pack of its
    domain, or the generic ones.
    """

    # Written to the metadata of the packs that hold the user's records.
    feature_schema_version: str
    # Gives the keys that names and codes are stored under.
    normalizer: "Normalizer"
    # Columns with these names are read as codes when the user lists none.
    code_columns: frozenset[str] = frozenset()
    # Names are stored under this key instead, if the profile accepts them. Links by
    # name then try both keys.
    name_profile: "NormalizationProfile | None" = None
    # Whether a name may link to an entity that has the normalizer's key of it. Read
    # only with name_profile.
    may_link: "Callable[[str, EntityRecord], bool] | None" = None


@dataclass(frozen=True, slots=True)
class MatchingMethods:
    """How the names of a pack match, besides the exact ones.

    Attributes:
        codes: Whether a code finds its owner.
        parts: Whether part of a name finds it.
        spelling: Whether a misspelt name, or one without its accents, finds it.
    """

    codes: bool = True
    parts: bool = True
    spelling: bool = True


@dataclass(frozen=True, slots=True)
class SuggestRules:
    """How ``suggest()`` treats the entity types of a pack.

    A pack declares them as the class attribute ``suggest_rules``, which a subclass
    inherits. A pack without the attribute has the empty rules. A type includes its
    subtypes.
    """

    # Types with prominence data. A complete name comes before longer names only if its
    # entity has enough prominence. In other types it always does.
    ranked_types: frozenset[str] = frozenset()
    # Types that fuzzy="auto" does not search for misspelt names.
    skip_fuzzy_types: frozenset[str] = frozenset()


class DomainPack(Protocol):
    """What a domain gives to the engine: its codes, its filters and its rules.

    The constructor is called with those of ``calibrator_path``, ``domain`` and
    ``methods`` that it declares. Only a pack that takes ``methods`` can be opened
    with other capabilities than the default matching.
    """

    @property
    def pack_id(self) -> str:
        """Unique identifier for this pack."""
        ...

    @property
    def methods(self) -> MatchingMethods:
        """How the names of this pack match."""
        ...

    @property
    def constraints(self) -> "Sequence[Constraint]":
        """The filters that this pack applies."""
        ...

    @property
    def calibrator(self) -> "Calibrator | None":
        """What turns the scores of this pack into calibrated ones."""
        ...

    @property
    def routing_hints(self) -> RoutingHints | None:
        """The entity types this pack holds."""
        ...

    @property
    def normalization_profile(self) -> "NormalizationProfile | None":
        """Domain-specific normalization profile."""
        ...

    @property
    def merge_normalizer(self) -> "Normalizer | None":
        """Normalizer for entity merge deduplication."""
        ...

    def find_codes(self, asked: "CodeQuery") -> "list[CodeOwner]":
        """Return the records that have the text as a code."""
        ...


class DomainRegistry:
    """Registry for domain packs.

    Example:
        registry = DomainRegistry()
        registry.register(GeoPack())
        registry.register(OrgPack())

        pack = registry.get("geo")
    """

    def __init__(self) -> None:
        self._packs: dict[str, DomainPack] = {}

    def register(self, pack: DomainPack, *, allow_replace: bool = False) -> None:
        """Register a domain pack.

        Args:
            pack: Pack implementing DomainPack protocol
            allow_replace: If True, allows replacing existing pack

        Raises:
            ValueError: If pack_id already registered and allow_replace=False
        """
        pack_id = pack.pack_id
        if pack_id in self._packs and not allow_replace:
            raise ValueError(f"Pack '{pack_id}' already registered")
        self._packs[pack_id] = pack

    def unregister(self, pack_id: str) -> None:
        """Unregister a domain pack.

        Args:
            pack_id: ID of pack to remove
        """
        self._packs.pop(pack_id, None)

    def get(self, pack_id: str) -> DomainPack | None:
        """Get a registered pack by ID.

        Args:
            pack_id: Pack identifier

        Returns:
            Pack instance or None if not found
        """
        return self._packs.get(pack_id)

    @property
    def available_packs(self) -> list[str]:
        """List of registered pack IDs."""
        return list(self._packs.keys())

    def all_packs(self) -> dict[str, DomainPack]:
        """Get all registered packs."""
        return self._packs.copy()


_pack_factories: dict[str, type] = {}


def register_pack_factory(pack_id: str, factory: type) -> None:
    """Register a pack factory for dynamic pack creation.

    Args:
        pack_id: Pack identifier
        factory: Pack class to instantiate
    """
    _pack_factories[pack_id] = factory


def get_pack_factory(pack_id: str) -> type | None:
    """Get a pack factory by ID.

    Args:
        pack_id: Pack identifier

    Returns:
        Pack class or None if not found
    """
    return _pack_factories.get(pack_id)


def pack_type_for(pack_id: str) -> type:
    """Return the pack class of a domain. An unregistered one uses the generic pack."""
    _ensure_builtin_factories()
    return _pack_factories.get(pack_id) or _pack_factories["custom"]


_BUILTIN_PACKS = {"geo": "GeoPack", "org": "OrgPack", "custom": "GenericPack"}


def _builtin_pack_type(pack_id: str) -> Any:
    """Import the built-in pack of a domain, or the generic one."""
    name = pack_id if pack_id in _BUILTIN_PACKS else "custom"
    return getattr(import_module(f"resolvekit._packs.{name}"), _BUILTIN_PACKS[name])


def _ensure_builtin_factories() -> None:
    """Lazily register built-in pack factories.

    Checks each built-in pack independently to avoid blocking
    one built-in if another was pre-registered with a custom factory.
    """
    for pack_id in _BUILTIN_PACKS:
        if pack_id not in _pack_factories:
            _pack_factories[pack_id] = _builtin_pack_type(pack_id)


def builtin_record_rules(domain: str) -> RecordRules:
    """Return the record rules of a domain when no pack of the user declares any."""
    return _builtin_pack_type(domain).record_rules


def record_rules_for(domain: str) -> RecordRules:
    """Return the record rules that the pack of a domain declares."""
    declared = getattr(_pack_factories.get(domain), "record_rules", None)
    if isinstance(declared, RecordRules):
        return declared
    return builtin_record_rules(domain)


# A dict, so that default_registry() needs no global statement.
_registry_state: dict[str, DomainRegistry | None] = {"instance": None}


def default_registry() -> DomainRegistry:
    """Get the default global registry.

    Lazily initializes with built-in packs on first access.
    """
    if _registry_state["instance"] is None:
        _ensure_builtin_factories()
        registry = DomainRegistry()
        for _, factory in _pack_factories.items():
            registry.register(factory())
        _registry_state["instance"] = registry
    instance = _registry_state["instance"]
    if instance is None:
        raise RuntimeError("Default registry initialization failed")
    return instance


def reset_default_registry() -> None:
    """Reset the default registry (for testing)."""
    _registry_state["instance"] = None
