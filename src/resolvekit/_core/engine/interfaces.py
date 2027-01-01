"""Core interfaces for pipeline components.

These interfaces define the extension points for the resolution engine.
Domain packs implement these to provide domain-specific behavior.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import (
    TYPE_CHECKING,
    ClassVar,
    Literal,
    Protocol,
    Self,
    TypeVar,
    runtime_checkable,
)

from resolvekit._core.explain import TraceSink
from resolvekit._core.model import (
    Candidate,
    CandidateEvidence,
    EntityRecord,
    FeatureVector,
    GenerationContext,
    MatchTier,
    Query,
    ReasonCode,
    ResolutionContext,
    ResolutionResult,
    ResolutionStatus,
    RetrievalSummary,
)
from resolvekit._core.store import EntityStore

if TYPE_CHECKING:
    from resolvekit._core.engine.loaded_groups import LoadedGroups
    from resolvekit._core.engine.suggest_rank import SuggestCandidate


TFeatures = TypeVar("TFeatures", bound=FeatureVector)


@dataclass
class PipelineResult:
    """Result from pipeline execution, including candidates.

    Attributes:
        result: The resolution result
        candidates: Full candidate list with all details
        pack_id: Domain pack ID that produced this result (for multi-pack resolution)
    """

    result: ResolutionResult
    candidates: list[Candidate] | None = None
    pack_id: str | None = None

    @property
    def _pack_normalizations(self) -> tuple[tuple[str, str], ...] | None:
        return getattr(self, "_matched_pack_keys", None)

    def _set_pack_normalizations(
        self, values: tuple[tuple[str, str], ...] | None
    ) -> None:
        self._matched_pack_keys = values


_TIMEOUT_RESULT = ResolutionResult(
    status=ResolutionStatus.ERROR,
    reasons=(ReasonCode.TIMEOUT,),
)


@dataclass(frozen=True)
class ScoreBand:
    """Per-pack metadata declaring what score ranges mean for cross-pack normalization."""

    high_floor: float  # Scores from here up are high
    medium_floor: float  # Scores from here up are medium
    low_floor: float  # Scores from here up are low


@dataclass(frozen=True)
class DecisionThresholds:
    """Thresholds for the decision policy, declared by the scorer.

    ML scorers and calibrators produce output on a different scale than
    heuristics. These thresholds tell the decision policy how to interpret
    the scorer's output.
    """

    score_threshold: float = 0.7
    min_gap: float = 0.1
    exact_code_min_score: float = 0.9


@runtime_checkable
class ScoringModel(Protocol):
    """Protocol for ML scoring models."""

    def predict(self, features: FeatureVector) -> float:
        """Return a score for the given features."""
        ...


@runtime_checkable
class ResolverBackend(Protocol):
    """Public runner contract consumed by the Resolver facade."""

    def resolve(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: TraceSink | None = None,
        deadline: float | None = None,
    ) -> ResolutionResult:
        """Resolve a query and return the final resolution result."""
        ...

    def resolve_detailed(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        trace_sink: TraceSink | None = None,
        deadline: float | None = None,
    ) -> PipelineResult:
        """Resolve a query and return full pipeline data including candidates."""
        ...

    def close(self) -> None:
        """Release resources held by the backend."""
        ...

    def get_entity(self, entity_id: str) -> EntityRecord | None:
        """Look up a fully hydrated entity by ID."""
        ...

    def bulk_get_entities(self, entity_ids: list[str]) -> dict[str, EntityRecord]:
        """Fetch multiple entities by ID; missing IDs are omitted from the result."""
        ...

    def entity_types_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        """Return the type of each entity. Missing and retired IDs are left out."""
        ...

    def ids_with_other_type(
        self, entity_ids: set[str], types: frozenset[str]
    ) -> set[str]:
        """Return those of *entity_ids* that have one of *types* in another module.

        Two of resolvekit's modules can hold one place under different types. Its
        record has the type of the first.
        """
        ...

    def canonical_names_by_id(self, entity_ids: set[str]) -> dict[str, str]:
        """Return the name of each entity. Missing and retired IDs are left out."""
        ...

    def codes_by_id(self, entity_ids: set[str], system: str) -> dict[str, str]:
        """Return the code in *system* of each entity.

        Retired IDs and entities without such a code are left out.
        """
        ...

    def lookup_code(
        self,
        system: str,
        value_norm: str,
        *,
        pack_filter: frozenset[str] | None = None,
    ) -> list[str]:
        """Look up entity IDs by code system and normalized value."""
        ...

    def lookup_user_code(
        self,
        system: str,
        value_norm: str,
        *,
        pack_filter: frozenset[str] | None = None,
    ) -> list[str]:
        """Like ``lookup_code``, keeping only hits from user data.

        User data is every row outside resolvekit's shipped modules.
        """
        ...

    @property
    def available_packs(self) -> frozenset[str]:
        """Return the set of valid pack identifiers for ``domain=``."""
        ...

    @property
    def available_entity_types(self) -> frozenset[str]:
        """Return all entity types declared across loaded packs."""
        ...

    @property
    def available_code_systems(self) -> frozenset[str]:
        """Return all code systems available across loaded stores."""
        ...

    def context_keys(self, domains: frozenset[str] | None = None) -> frozenset[str]:
        """Return the fields of a context that *domains*, or any domain, can apply."""
        ...

    @property
    def available_attributes(self) -> frozenset[str]:
        """Return all attribute names in the loaded stores.

        The first read may scan every entity. Implementations keep the answer.
        """
        ...

    def get_reverse_relations(
        self,
        *,
        entity_id: str,
        relation_type: str,
        as_of: date | None = None,
    ) -> list[str]:
        """Return entity IDs that have a relation of relation_type pointing to entity_id."""
        ...

    def bulk_get_reverse_relations(
        self,
        *,
        entity_ids: Collection[str],
        relation_type: str,
        as_of: date | None = None,
    ) -> dict[str, list[str]]:
        """Return what ``get_reverse_relations`` returns for each entity.

        Entities without any such relation are left out.
        """
        ...

    def get_relations_as_of(
        self,
        *,
        entity_id: str,
        relation_type: str,
        as_of: date,
    ) -> frozenset[str]:
        """Return the set of target entity IDs for a relation as of a given date."""
        ...

    def list_entities_by_type(
        self,
        *,
        entity_type: str,
    ) -> list[EntityRecord]:
        """Return all entities with the given entity_type across loaded stores."""
        ...

    def lookup_pack_id(self) -> str | None:
        """Return the single pack ID for single-pack backends; None for multi-pack."""
        ...

    def lookup_name_exact(
        self,
        *,
        value: str,
        pack_filter: frozenset[str] | None = None,
    ) -> list[tuple[str, str]]:
        """Return (pack_id, entity_id) pairs matching the given name exactly."""
        ...

    def lookup_code_attributed(
        self,
        *,
        system: str,
        value_norm: str,
        pack_filter: frozenset[str] | None = None,
    ) -> list[tuple[str, str]]:
        """Return (pack_id, entity_id) pairs matching the code in the given system."""
        ...

    def normalize_code_value(
        self, system: str, value: str, *, pack_filter: frozenset[str] | None = None
    ) -> str:
        """Normalize *value* for *system* using the owning pack's code normalizer.

        Routes to the normalizer of the first in-scope pack that declares *system*
        in its ``available_code_systems``.  Falls back to
        ``BaseNormalizer().normalize_code`` when no pack owns the system.

        Args:
            system: Code system name (e.g., ``"iso3"``, ``"duns"``).
            value: Raw query value.
            pack_filter: When set, restrict the search to those pack IDs.

        Returns:
            Normalized code value ready for a single ``lookup_code`` call.
        """
        ...

    def store_for_domain(self, domain: str) -> EntityStore:
        """Return the EntityStore whose domain pack ID equals *domain*.

        Raises:
            ValueError: If no store is found for the given domain.
        """
        ...

    def suggest_prefix(
        self,
        *,
        query_norm: str,
        top_k: int,
        entity_type_prefixes: frozenset[str] | None = None,
        fuzzy: Literal["auto", "always", "never"] = "auto",
        deadline: float | None = None,
        pack_filter: frozenset[str] | None = None,
        _every: bool = False,
    ) -> list[SuggestCandidate]:
        """Return a ranked list of suggest candidates for a normalized prefix query.

        Implementations should union exact-prefix, token-infix, and (when
        permitted) fuzzy candidates, deduplicate by entity_id, and return at
        most ``top_k`` results sorted by ``suggest_rank.sort_key``.

        Args:
            query_norm: Normalized query prefix.
            top_k: Maximum number of candidates to return.
            entity_type_prefixes: When set, restrict candidates to entity types
                that start with one of these prefixes.
            fuzzy: ``"auto"`` runs fuzzy only on small sets of names, without
                the ``skip_fuzzy_types`` of a pack;
                ``"always"`` forces fuzzy regardless; ``"never"`` skips fuzzy.
            deadline: Absolute ``time.monotonic()`` deadline.  When exceeded
                before the fuzzy phase, return partial results rather than
                raising.
            pack_filter: When set, restrict to these pack IDs.
            _every: Return every candidate that was read, also after ``top_k``.

        Returns:
            Sorted ``list[SuggestCandidate]``, at most ``top_k`` entries unless
            *_every* is set.
        """
        return []

    def suggest_code(
        self,
        query: Query,
        context: ResolutionContext,
        *,
        entity_type_prefixes: frozenset[str] | None = None,
        deadline: float | None = None,
    ) -> list[SuggestCandidate]:
        """Return the entities whose code is the text, as ``resolve()`` reads it.

        Args:
            query: The text, with the packs to search.
            context: What to search in them.
            entity_type_prefixes: When set, restrict candidates to these entity types
                and their subtypes.
            deadline: Absolute ``time.monotonic()`` deadline. When it passes, the list
                is empty.
        """
        return []


class SourcePhase(StrEnum):
    """When the engine runs a source."""

    RETRIEVE = "retrieve"  # Finds candidates.
    RERANK = "rerank"  # Adds evidence to the candidates already found.


_REMOVED_ATTRIBUTES = {
    "requires_existing_candidates": (
        "set phase = SourcePhase.RERANK for a source that needs candidates"
    ),
    "reason_code": "the reason follows from the match_tier of each evidence",
}


class SpellingSuggestion(Protocol):
    """One stored spelling that is close to a text."""

    @property
    def term(self) -> str:
        """The normalized spelling."""
        ...


class CandidateSource(ABC):
    """Interface for candidate generators.

    Each source produces candidate evidence entries. The engine handles
    merging evidence into Candidate objects.
    """

    # Whether the source looks up the stored names behind an unaccented mention.
    _links_detected_names: bool = False

    # The kinds of name that the terms of spelling_suggestions() are looked up
    # as. None allows every kind.
    _name_kinds: set[str] | None = None

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique name for this source (e.g., 'exact_code', 'fts')."""
        ...

    @property
    @abstractmethod
    def tier(self) -> MatchTier:
        """The kind of match this source finds, such as ``MatchTier.FTS``.

        The engine reads it before the source runs. Each piece of evidence carries
        its own ``match_tier``, which is usually this one.
        """
        ...

    phase: SourcePhase = SourcePhase.RETRIEVE

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        for name, advice in _REMOVED_ATTRIBUTES.items():
            # Reads inherited attributes too. Without the error, the engine would
            # ignore the attribute and the results would change.
            if hasattr(cls, name):
                raise TypeError(
                    f"{cls.__name__} sets {name}, which is removed; {advice}"
                )

    def should_skip(self, found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
        """Whether earlier evidence makes this source unnecessary.

        Called in the retrieve phase, before the source runs.

        Args:
            found: Evidence from earlier sources, by entity ID.
        """
        return False

    def should_stop(self, found: Mapping[str, Sequence[CandidateEvidence]]) -> bool:
        """Whether to leave out the retrieve sources after this one.

        Called in the retrieve phase, after this source has found something.
        Rerank sources still run.

        Args:
            found: All evidence so far, including this source's, by entity ID.
        """
        return False

    def spelling_suggestions(self, text: str) -> Sequence[SpellingSuggestion]:
        """Return stored spellings close to *text*, best first.

        The engine lists their entities as candidates when nothing matches. The
        default is empty, for sources that do not correct spelling.
        """
        return ()

    def warm(self) -> None:  # noqa: B027 - intentional no-op default, subclasses override to build indexes
        """Eagerly build any lazily-constructed internal index.

        Default is a no-op. Sources with expensive lazy initialization
        (e.g. SymSpell dictionary indexes) override this to build now,
        idempotently and thread-safely.
        """

    def _warm_from(self, store: EntityStore) -> None:
        """Eagerly build every lazy index, including those read from *store*.

        Runners call this. The default is ``warm()``, for sources whose index
        does not come from the store.
        """
        self.warm()

    @abstractmethod
    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        """Generate candidate evidence.

        Args:
            ctx: Generation context containing query, store, budget, trace, etc.

        Returns:
            List of evidence entries (one per matched entity)
        """
        ...


class Constraint(ABC):
    """Interface for constraints (hard filters and soft enrichers).

    Constraints can:
    - Filter out candidates (hard constraint)
    - Add constraint features (soft signal)

    Each candidate gets a ConstraintOutcome appended.

    Attributes:
        context_keys: The fields of the context that the constraint applies. A call
            that gives a field raises an error if no constraint of the domains
            searched applies it.
    """

    context_keys: ClassVar[frozenset[str]] = frozenset()

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique name for this constraint."""
        ...

    def retrieval_scope(self, context: ResolutionContext) -> bool | None:
        """Whether this constraint is an active, evidence-independent hard filter.

        Return ``True`` only for an ID-based filter whose result and outcomes can
        be reused on the eventual candidate. ``False`` declares a constraint that
        is inactive, soft, or drops only duplicates of a kept candidate. The
        default leaves extension constraints in scoring.
        """
        return None

    def _applies_to(self, store: EntityStore) -> bool:
        """Whether *store* can hold records that this constraint tells apart.

        Runners ask once, when they open, and leave out a constraint that does not.
        """
        return True

    def _accepts_parent(self, parent_id: str) -> bool:
        """Whether this constraint can use a parent that no loaded module describes."""
        return False

    def _admitted(
        self, context: ResolutionContext, entity_ids: set[str], store: EntityStore
    ) -> set[str] | None:
        """Return the entities that :meth:`apply` keeps for most texts.

        This filters a whole catalogue, for which ``apply`` is too slow. None means
        that there is no fast form, and ``apply`` decides.
        """
        return None

    def _named(
        self, query: Query, context: ResolutionContext, store: EntityStore
    ) -> set[str] | None:
        """Return the only entities that the text of *query* leaves of the admitted.

        None means that the text excludes nothing.
        """
        return None

    @abstractmethod
    def apply(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        store: EntityStore,
        trace: TraceSink,
    ) -> list[Candidate]:
        """Apply constraint to candidates.

        May filter candidates (return fewer) or just add outcomes.

        Args:
            query: The resolution query
            context: Resolution context
            candidates: Candidates to check
            store: Entity data store
            trace: Trace sink

        Returns:
            Filtered/updated candidates
        """
        ...


class GroupConstraint(Constraint):
    """A constraint that reads country groups.

    A pack can serve several resolvers, so its constraints hold no groups. Each
    runner asks for a copy that reads its own.
    """

    @abstractmethod
    def with_groups(self, groups: LoadedGroups) -> Self:
        """Return a copy of this constraint that reads *groups*."""
        ...


class FeatureExtractor(ABC):
    """Interface for feature extraction.

    Domain packs own feature extraction. The extractor produces
    a typed FeatureVector that matches the pack's schema version.
    """

    @property
    @abstractmethod
    def schema_version(self) -> str:
        """Feature schema version this extractor produces."""
        ...

    def _read_query(  # noqa: B027 - intentional no-op default for extractors that judge each candidate alone
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        store: EntityStore,
    ) -> None:
        """Mark the candidates with what only the whole eligible list shows.

        Runs once per query, after the constraints and before ``extract()``.
        """

    @abstractmethod
    def extract(
        self,
        query: Query,
        context: ResolutionContext,
        candidate: Candidate,
        store: EntityStore,
        trace: TraceSink,
    ) -> FeatureVector:
        """Extract features for a candidate.

        Args:
            query: The resolution query
            context: Resolution context
            candidate: Candidate to extract features for
            store: Entity data store
            trace: Trace sink

        Returns:
            Typed feature vector matching schema_version
        """
        ...


class Scorer(ABC):
    """Interface for scoring and calibration.

    Scorers convert feature vectors into scores.
    """

    @abstractmethod
    def score(self, features: FeatureVector, retrieval: RetrievalSummary) -> float:
        """Compute raw score from features.

        Args:
            features: Feature vector from extractor
            retrieval: Retrieval summary with source signals

        Returns:
            Raw score (unbounded, will be calibrated)
        """
        ...

    @abstractmethod
    def calibrate(self, raw_score: float, query: Query, candidate: Candidate) -> float:
        """Put a raw score on the scale from 0 to 1.

        Args:
            raw_score: Score from score()
            query: The query
            candidate: The candidate

        Returns:
            Score (0-1)
        """
        ...

    @property
    def _scores_are_probabilities(self) -> bool:
        """Whether the configured calibration step yields probabilities."""
        return False

    @property
    def scorer_type(self) -> str:
        """Return 'heuristic' or 'model' for trace metadata."""
        return "heuristic"

    @property
    def score_band(self) -> ScoreBand | None:
        """Optional: declare a score band for cross-pack normalization."""
        return None

    @property
    def decision_thresholds(self) -> DecisionThresholds:
        """Thresholds appropriate for this scorer's output distribution.

        Decision policies should use these rather than hardcoded constants,
        since ML models and calibrators produce scores on a different scale
        than heuristic scorers.
        """
        return DecisionThresholds()


class DecisionPolicy(ABC):
    """Interface for final decision making.

    Decides the resolution status using calibrated scores,
    constraints, and domain-specific rules.
    """

    @abstractmethod
    def decide(
        self,
        query: Query,
        context: ResolutionContext,
        candidates: list[Candidate],
        trace: TraceSink,
    ) -> ResolutionResult:
        """Make final resolution decision.

        Args:
            query: The resolution query
            context: Resolution context
            candidates: Scored candidates (sorted by score)
            trace: Trace sink

        Returns:
            Final ResolutionResult
        """
        ...

    def _text_identifies(
        self,
        text: str,
        entity: EntityRecord,
        *,
        typed: str,
        context: ResolutionContext,
        store: EntityStore,
    ) -> bool:
        """Whether *text* is enough of a name of *entity* to match it.

        Args:
            text: The query, or the query with its spelling corrected.
            entity: The entity, with every stored name and code.
            typed: The query, without a correction.
            context: Resolution context for the call.
            store: The store of the entity.

        Returns:
            True by default, which accepts any part of a name.
        """
        return True

    def _is_elsewhere(self, entity_id: str, context: ResolutionContext) -> bool:
        """Whether an entity belongs to another country than *context* names.

        Such an entity does not compete when the text is not enough of its name.

        Returns:
            False by default.
        """
        return False

    def _is_foreign(self, entity: EntityRecord, context: ResolutionContext) -> bool:
        """Whether ``on_ambiguous="best"`` leaves *entity* out for its country.

        Args:
            entity: A candidate of an ambiguous result.
            context: Names a country, as ``country`` or as a parent.

        Returns:
            False by default.
        """
        return False

    def _lacks_country(
        self,
        texts: Sequence[str],
        entity: EntityRecord,
        *,
        context: ResolutionContext,
        store: EntityStore,
    ) -> bool:
        """Whether *entity* matches only by a name that other countries use too.

        Args:
            texts: The keys of the query, or of its corrected spelling.
            entity: The matched entity, with every stored name.
            context: Resolution context for the call.
            store: The store of the entity.

        Returns:
            False by default. If true, the result is ambiguous.
        """
        return False
