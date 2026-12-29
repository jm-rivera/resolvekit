"""Resolution result models - the stable public contract."""

from __future__ import annotations

import math
import weakref
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from resolvekit.core.model.entity import EntityRecord

if TYPE_CHECKING:
    from resolvekit.core.explain.protocol import Explainer
    from resolvekit.core.explain.scorecard import Scorecard, Verbosity
    from resolvekit.core.model.matcher_answers import RowAnswers
    from resolvekit.core.model.query import ResolutionContext


class Cause:
    """The exception behind an error result, kept so that an error can name it.

    It takes no part in comparing results, and is left out when they are pickled or
    deep-copied. The tracebacks of the exception and of its explicit causes are
    dropped, and so are implicitly chained exceptions, because their frames would
    keep the resolver alive.
    """

    __slots__ = ("error",)

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        seen: set[int] = set()
        linked: BaseException | None = error
        while linked is not None and id(linked) not in seen:
            seen.add(id(linked))
            linked.__traceback__ = None
            # The implicit chain can end at an exception the caller is handling.
            linked.__context__ = None
            linked = linked.__cause__

    def __eq__(self, other: object) -> bool:
        return other is None or isinstance(other, Cause)

    def __hash__(self) -> int:
        return hash(None)

    def __reduce__(self) -> tuple[type[Cause], tuple[()]]:
        return Cause, ()


class MatchClass(StrEnum):
    """How the candidate was matched during a suggest() call."""

    EXACT_PREFIX = "exact_prefix"
    TOKEN_PREFIX = "token_prefix"
    INFIX = "infix"
    FUZZY = "fuzzy"


class SuggestionResult(BaseModel):
    """A single ranked suggestion returned by ``Resolver.suggest()``.

    Attributes:
        entity_id: The entity identifier.
        canonical_name: The entity's canonical name, or ``None`` when unavailable.
        entity_type: Entity type string (e.g. ``"geo.country"``).
        pack_id: Pack that produced this candidate.
        match_class: How the candidate was found (prefix, infix, fuzzy).
        fuzzy_score: Raw ``partial_ratio`` score 0-100 from RapidFuzz.
            ``None`` unless ``match_class == FUZZY``; not a calibrated probability.
        ranking_quality: Tier-based honesty hint.  ``"ranked"`` when the tier
            has live prominence data (currently ``geo.country``); ``"unranked"``
            otherwise.  A country with no prominence value still reports
            ``"ranked"`` — the hint is tier-based, not per-candidate.
        display: ``to=``-rendered output string, or None when the entity
            has no such output.
        highlight_ranges: Unicode **code-point** offsets (NOT UTF-16),
            end-exclusive, into ``display``; JS/browser callers must convert.
            Empty list when no reliable span is available (e.g. fuzzy matches).
    """

    model_config = ConfigDict(frozen=True)

    entity_id: str
    canonical_name: str | None = None
    entity_type: str | None = None
    pack_id: str | None = None
    match_class: MatchClass
    fuzzy_score: float | None = None
    ranking_quality: Literal["ranked", "unranked"]
    display: str | None = None
    highlight_ranges: list[tuple[int, int]] = Field(default_factory=list)


class ResolutionStatus(StrEnum):
    """Explicit resolution status - never None."""

    RESOLVED = "resolved"  # One entity matched above the threshold
    AMBIGUOUS = "ambiguous"  # Multiple plausible matches
    NO_MATCH = "no_match"  # No candidates found or all below threshold
    ERROR = "error"  # Internal error during resolution


class MatchTier(StrEnum):
    """Quality tier for a match or near-match."""

    EXACT_CODE = "exact_code"
    EXACT_NAME = "exact_name"
    ACRONYM = "acronym"
    FTS = "fts"
    FUZZY = "fuzzy"
    # An inexact custom matcher proposed the entity.
    SUGGESTED = "suggested"
    FALLBACK = "fallback"


class RefinementHint(StrEnum):
    """Which ResolutionContext field would most improve the next attempt."""

    ENTITY_TYPES = "entity_types"
    PARENT_IDS = "parent_ids"
    COUNTRY = "country"
    DID_YOU_MEAN = "did_you_mean"


# DID_YOU_MEAN is intentionally last: its multi-line output is a fallback,
# not the default when the pipeline supplies multiple hints simultaneously.
_REFINEMENT_HINT_PRIORITY: tuple[RefinementHint, ...] = (
    RefinementHint.ENTITY_TYPES,
    RefinementHint.COUNTRY,
    RefinementHint.PARENT_IDS,
    RefinementHint.DID_YOU_MEAN,
)


class ReasonCode(StrEnum):
    """Stable reason codes for monitoring and debugging.

    These codes explain WHY a particular status was returned.
    They're invaluable for debugging and monitoring resolution quality.

    Note: ``ResolutionResult.reasons`` has one element, except on an error result
    whose searches failed in different ways, which has one for each way.
    """

    # Match reasons
    EXACT_CODE_MATCH = "exact_code_match"
    EXACT_NAME_MATCH = "exact_name_match"
    ACRONYM_MATCH = "acronym_match"
    FTS_MATCH = "fts_match"
    FUZZY_MATCH = "fuzzy_match"
    PARENT_CONTEXT_TIEBREAK = "parent_context_tiebreak"
    # A custom matcher named the entity as certain, or suggested it.
    MATCHER_EXACT = "matcher_exact"
    MATCHER_SUGGESTION = "matcher_suggestion"

    # No match reasons
    NO_CANDIDATES = "no_candidates"
    FILTERED_BY_CONSTRAINT = "filtered_by_constraint"
    BELOW_THRESHOLD = "below_threshold"
    # The best match corrects more letters than a text of this length allows.
    WEAK_SPELLING_CORRECTION = "weak_spelling_correction"
    # The text is only part of the best match's name, and does not identify it.
    PARTIAL_NAME = "partial_name"
    # The best match was weaker than the caller's ``min_tier``.
    BELOW_MIN_TIER = "below_min_tier"
    # A custom matcher named an entity that no loaded domain holds.
    MATCHER_UNKNOWN_ENTITY = "matcher_unknown_entity"
    # An exact custom matcher said that the text names no entity.
    MATCHER_REJECTED = "matcher_rejected"

    # Ambiguous reasons
    AMBIGUOUS_LOW_GAP = "ambiguous_low_gap"
    AMBIGUOUS_MULTIPLE_EXACT = "ambiguous_multiple_exact"
    AMBIGUOUS_INCOMPLETE_EVIDENCE = "ambiguous_incomplete_evidence"
    ACRONYM_MATCH_AMBIGUOUS = "acronym_match_ambiguous"
    AMBIGUOUS_DOMAIN_COLLISION = "ambiguous_domain_collision"
    AMBIGUOUS_SIBLING_ENTITIES = "ambiguous_sibling_entities"
    # A custom matcher disagrees with the stored names, the built-in match or
    # another answer. No preference settles it.
    MATCHER_CONFLICT = "matcher_conflict"

    # Tiebreak reasons (emitted by Resolver, not by pack decision policies)
    # GROUP_PREFERENCE_TIEBREAK: emitted when an AMBIGUOUS result is promoted to
    # RESOLVED because exactly one of the top-2 candidates is a pack-declared group type.
    GROUP_PREFERENCE_TIEBREAK = "group_preference_tiebreak"

    # HIERARCHY_PREFERENCE_TIEBREAK: emitted when a near-tie is broken because the
    # top candidate strictly outranks every close runner-up in the geo hierarchy
    # (e.g. a continent winning over a same-named sub-continental region).
    HIERARCHY_PREFERENCE_TIEBREAK = "hierarchy_preference_tiebreak"

    # TYPE_PREFERENCE_TIEBREAK: emitted when the caller's ``prefer_types`` fits
    # exactly one of the entities that match the query exactly.
    TYPE_PREFERENCE_TIEBREAK = "type_preference_tiebreak"

    # Error reasons
    STORE_ERROR = "store_error"
    MODEL_MISSING_FALLBACK_USED = "model_missing_fallback_used"
    INTERNAL_ERROR = "internal_error"
    TIMEOUT = "timeout"
    # A custom matcher raised an error or returned something that is not valid.
    MATCHER_FAILED = "matcher_failed"

    # Context-related
    CONTEXT_PARENT_NOT_FOUND = "context_parent_not_found"
    CONTEXT_TYPE_MISMATCH = "context_type_mismatch"
    CONTEXT_PARENT_CONFLICT = "context_parent_conflict"
    CONTEXT_COUNTRY_CONFLICT = "context_country_conflict"
    INVALID_QUERY = "invalid_query"
    INVALID_INPUT_TYPE = "invalid_input_type"
    SENTINEL_BLOCKED = "sentinel_blocked"


class CandidateEvidenceSummary(BaseModel):
    """Minimal evidence summary for public results.

    A safe subset of CandidateEvidence for user-facing results.
    """

    model_config = ConfigDict(frozen=True)

    source_name: str = Field(..., min_length=1)
    matched_field: str | None = Field(default=None)
    matched_value: str | None = Field(default=None)


class CandidateSummary(BaseModel):
    """Summary of a candidate for public results.

    Contains only the information safe and useful to return to callers.
    Bounded in size to prevent result bloat.

    Attributes:
        entity_id: The entity ID
        score: How strong the evidence for this candidate is, from 0 to 1
        top_evidence: Key evidence (limited to top 3)
        key_features: Selected features for transparency (limited set)
        parent_name: Human-readable name of the parent entity (e.g. country or
            administrative container). Only populated for AMBIGUOUS results and
            ``diagnostics.search`` hits.
        parent_country: ISO alpha-2 code of the country the entity belongs to.
            Only populated for AMBIGUOUS results and ``diagnostics.search`` hits.
        is_spelling_correction: True when the entity was found only after
            correcting the query's spelling or adding its missing accents.
            ``match_tier`` is then ``fuzzy``.
    """

    model_config = ConfigDict(frozen=True)

    entity_id: str = Field(..., min_length=1)
    score: float | None = Field(default=None, ge=0.0, le=1.0)
    canonical_name: str | None = Field(default=None)
    entity_type: str | None = Field(default=None)
    pack_id: str | None = Field(default=None)
    match_tier: MatchTier | None = Field(default=None)
    top_evidence: tuple[CandidateEvidenceSummary, ...] = Field(default=(), max_length=3)
    key_features: dict[str, float | bool | None] = Field(default_factory=dict)
    parent_name: str | None = Field(default=None)
    parent_country: str | None = Field(default=None)
    is_spelling_correction: bool = Field(default=False)

    if not TYPE_CHECKING:

        def __getattr__(self, name: str) -> object:
            if name == "confidence":
                raise AttributeError("confidence is now score")
            return super().__getattr__(name)

    def __repr__(self) -> str:  # explicit by design
        score = f"{self.score:.2f}" if self.score is not None else "?"
        ev = len(self.top_evidence)
        pack = f" [{self.pack_id}]" if self.pack_id else ""
        ev_str = f" ({ev} evidence)" if ev else ""
        return f"CandidateSummary({self.entity_id!r}, score={score}{pack}{ev_str})"


class Trace(BaseModel):
    """Optional detailed trace for debugging.

    Only populated when trace_level is FULL.
    Contains step-by-step events from the pipeline.
    """

    model_config = ConfigDict(frozen=True)

    events: list[dict[str, Any]] = Field(default_factory=list)
    timing_ms: dict[str, float] = Field(default_factory=dict)


class ResolutionResult(BaseModel):
    """The stable public contract for resolution results.

    CRITICAL: status is NEVER None. Every resolution returns an explicit status.

    Attributes:
        status: RESOLVED, AMBIGUOUS, NO_MATCH, or ERROR
        entity_id: The resolved entity ID (only if RESOLVED)
        entity: Full entity record (optional, only if requested). ``iso2``,
            ``iso3``, ``name`` and ``flag`` work without it while the resolver
            is open.
        score: How strong the evidence for the match is, from 0 to 1. A near
            miss keeps the score of its closest candidate
        candidates: Top-k candidate summaries (bounded)
        reasons: Reason codes explaining the result
        is_spelling_correction: True when the match was reached only after
            correcting the query's spelling. ``match_tier`` is then ``fuzzy``.
        trace: Detailed trace (only if requested)
    """

    model_config = ConfigDict(frozen=True)

    # The entity read for the shortcuts. Pydantic leaves a slot out of copies,
    # equality, dumps and pickles.
    __slots__ = ("_loaded_entity",)

    status: ResolutionStatus = Field(..., description="Explicit status, never None")
    entity_id: str | None = Field(default=None)
    entity: EntityRecord | None = Field(default=None)
    score: float | None = Field(default=None, ge=0.0, le=1.0)
    pack_id: str | None = Field(default=None)
    match_tier: MatchTier | None = Field(default=None)
    candidates: tuple[CandidateSummary, ...] = Field(default=(), max_length=10)
    reasons: tuple[ReasonCode, ...] = Field(default=())
    refinement_hints: tuple[RefinementHint, ...] = Field(default=(), max_length=4)
    query_text: str | None = Field(default=None)
    trace: Trace | None = Field(default=None)
    is_spelling_correction: bool = Field(default=False)

    # Weakref back to the Explainer (Resolver) that produced this result.
    # Set by Resolver._resolve_inner post-finalize; None on detached results
    # (deserialized from JSON, constructed in tests, etc.).
    # Typed as Explainer (protocol) so model/ has no import from api/.
    _explainer: weakref.ref[Explainer] | None = PrivateAttr(default=None)
    # Literal code ties are unranked. Keep the full set for ambiguity errors
    # while the serializable candidate summary remains bounded.
    _explicit_candidates: tuple[CandidateSummary, ...] = PrivateAttr(default=())

    # Only genuine calibrated assignments carry probability evidence. Keep it
    # on the owning decision so ordinary candidate copies remain lightweight.
    _calibrated_scores: tuple[tuple[str, str, float], ...] = PrivateAttr(default=())
    _candidate_preview_complete: bool = PrivateAttr(default=False)

    # The packs that failed, and the packs that answered although a retrieval
    # source failed. Evaluation reports both. See ``_unless_undecided``.
    _pack_failures: tuple[tuple[str, tuple[ReasonCode, ...]], ...] = PrivateAttr(
        default=()
    )

    # True when a matcher rejected the text in every domain of the row. No search
    # could then have found an answer.
    _is_rejected: bool = PrivateAttr(default=False)

    # The first exception, on an error result or beside ``_pack_failures``.
    _cause: Cause | None = PrivateAttr(default=None)

    # Strongest tier whose evidence was cut off, on an incomplete result. None
    # there means unknown, which counts as exact.
    _incomplete_tier: MatchTier | None = PrivateAttr(default=None)

    # Exact matches that an ambiguous result has no room for in ``candidates``.
    # A tie-break needs all of them to tell that a match is the only one.
    _unlisted_exact: tuple[CandidateSummary, ...] = PrivateAttr(default=())

    # True when this pack knows the query as a code whose owners are all outside
    # the caller's scope, so other packs may not match its letters approximately.
    _code_out_of_scope: bool = PrivateAttr(default=False)

    # Entity this pack's match is named after, such as the country an agency
    # reports for. The match yields when another pack resolves the query to it.
    _named_after: str | None = PrivateAttr(default=None)

    # True when the match is a place whose government data may list under its name.
    # An agency with exactly that name yields to it.
    _is_governed: bool = PrivateAttr(default=False)

    # Candidates that cannot be the answer: spelling corrections of text that is
    # too short, and names of which the text is only a part. They compete, but no
    # tie-break may pick one.
    _rejected_ids: frozenset[str] = PrivateAttr(default=frozenset())

    # True when the text is part of the names of several entities, none of which it
    # identifies. Another pack's match then competes as it does with an ambiguity.
    _part_of_several: bool = PrivateAttr(default=False)

    # What the custom matchers answered, so that explain() does not ask again.
    _matcher_answers: RowAnswers | None = PrivateAttr(default=None)

    # How ``min_tier``, a type preference or the first date of a group changed the
    # outcome, one sentence or two for each change. explain() shows them.
    _applied_rules: tuple[str, ...] = PrivateAttr(default=())

    # True when the query is in capitals and this pack read it as the name of a
    # place. The match yields when another pack has the text as a name or acronym.
    _place_in_capitals: bool = PrivateAttr(default=False)

    # The merged answer had that place not yielded, for a caller whose rules do
    # not accept the match it yielded to.
    _before_yield: ResolutionResult | None = PrivateAttr(default=None)

    # Call-owned provenance, attached after decision caching.
    _resolve_domain: tuple[str, ...] | None = PrivateAttr(default=None)
    _resolve_context: ResolutionContext | None = PrivateAttr(default=None)
    _resolve_timeout: float | None = PrivateAttr(default=None)
    _explanation_source: str | None = PrivateAttr(default=None)
    _raw_decision: ResolutionResult | None = PrivateAttr(default=None)

    def _bind_explanation(
        self,
        ref: weakref.ref[Explainer],
        *,
        domain: frozenset[str] | None = None,
        context: ResolutionContext | None = None,
        timeout: float | None = None,
        source: str | None = None,
    ) -> ResolutionResult:
        self._explainer = ref
        self._resolve_domain = tuple(sorted(domain)) if domain is not None else None
        self._resolve_context = (
            context.model_copy(deep=True)
            if context is not None and source is None
            else None
        )
        self._resolve_timeout = timeout
        self._explanation_source = source
        return self

    @classmethod
    def _from_error(cls, error: Exception | None) -> ResolutionResult:
        """Return the result of a lookup that *error* stopped."""
        result = cls(
            status=ResolutionStatus.ERROR,
            reasons=(ReasonCode.INTERNAL_ERROR,),
        )
        result._cause = Cause(error)
        return result

    def _unless_undecided(self) -> ResolutionResult:
        """Return an error in place of no match when part of the search failed.

        The part that failed could have found the answer. The candidates stay in
        view. Any other status stands, and so does a rejection in every domain.
        """
        if (
            self.status is not ResolutionStatus.NO_MATCH
            or not self._pack_failures
            or self._is_rejected
        ):
            return self
        reasons = (reason for _, reasons in self._pack_failures for reason in reasons)
        return self.model_copy(
            update={
                "status": ResolutionStatus.ERROR,
                "score": None,
                "match_tier": None,
                "is_spelling_correction": False,
                "reasons": tuple(dict.fromkeys(reasons)),
                "refinement_hints": (),
            }
        )

    # ------------------------------------------------------------------
    # Pickle support — drop the unpicklable weakref on serialization
    # ------------------------------------------------------------------

    def __getstate__(self) -> dict[str, Any]:
        state = super().__getstate__()
        # Null out the _explainer weakref; weakrefs are never valid cross-process.
        # The unpickled result will use the existing graceful path in explain()
        # (raises ExplainNotAvailableError when ref is None).
        priv = state.get("__pydantic_private__")
        if priv is not None and priv.get("_explainer") is not None:
            state = dict(state)
            state["__pydantic_private__"] = {**priv, "_explainer": None}
        return state

    if not TYPE_CHECKING:

        def __getattr__(self, name: str) -> object:
            if name == "confidence":
                raise AttributeError("confidence is now score")
            return super().__getattr__(name)

    # ------------------------------------------------------------------
    # Entity shortcuts
    # ------------------------------------------------------------------

    def _shortcut_entity(self) -> EntityRecord | None:
        """Return the entity behind the shortcuts, or None without a match.

        Reads the record from the live resolver when ``entity`` is not attached,
        and keeps it for later calls. ``entity`` itself stays unset.
        """
        if self.entity is not None:
            return self.entity
        if not self.is_resolved:
            return None
        try:
            return object.__getattribute__(self, "_loaded_entity")
        except AttributeError:
            entity = self._read_entity()
        # The model is frozen, so its own __setattr__ refuses.
        object.__setattr__(self, "_loaded_entity", entity)
        return entity

    def _read_entity(self) -> EntityRecord:
        from resolvekit.core.errors import ResolutionError

        resolver = self._explainer() if self._explainer is not None else None
        cause: RuntimeError | None = None
        reason = "the result has no live resolver"
        if resolver is not None and self.entity_id is not None:
            try:
                entity = resolver._read_entity(self.pack_id, self.entity_id)
            except RuntimeError as exc:  # The resolver has been closed.
                cause = exc
                reason = str(exc)
            else:
                if entity is not None:
                    return entity
                reason = "the resolver holds no such record"
        raise ResolutionError(
            status=self.status,
            candidates=self.candidates,
            message=f"cannot read the entity {self.entity_id!r}: {reason}",
            hint=(
                "keep the resolver in a variable and open while you use the "
                "result, or call resolve() with include_entity=True"
            ),
        ) from cause

    @property
    def iso2(self) -> str | None:
        """ISO 3166-1 alpha-2 code of the matched entity.

        Read from the live resolver when ``entity`` is not attached. None when
        there is no match or the entity has no such code.

        Raises:
            ResolutionError: If the result is resolved and its entity cannot be
                read, because the result is detached or its resolver is closed.
        """
        entity = self._shortcut_entity()
        return entity.iso2 if entity is not None else None

    @property
    def iso3(self) -> str | None:
        """ISO 3166-1 alpha-3 code of the matched entity.

        Read from the live resolver when ``entity`` is not attached. None when
        there is no match or the entity has no such code.

        Raises:
            ResolutionError: If the result is resolved and its entity cannot be
                read, because the result is detached or its resolver is closed.
        """
        entity = self._shortcut_entity()
        return entity.iso3 if entity is not None else None

    @property
    def name(self) -> str | None:
        """Canonical name of the matched entity, or None when there is no match.

        Read from the live resolver when ``entity`` is not attached.

        Raises:
            ResolutionError: If the result is resolved and its entity cannot be
                read, because the result is detached or its resolver is closed.
        """
        entity = self._shortcut_entity()
        return entity.canonical_name if entity is not None else None

    @property
    def flag(self) -> str | None:
        """Flag emoji of the matched entity.

        Read from the live resolver when ``entity`` is not attached. None when
        there is no match or the entity has no flag.

        Raises:
            ResolutionError: If the result is resolved and its entity cannot be
                read, because the result is detached or its resolver is closed.
        """
        entity = self._shortcut_entity()
        return entity.flag if entity is not None else None

    # ------------------------------------------------------------------
    # Serialisation helpers
    # ------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict (delegates to ``model_dump()``)."""
        return self.model_dump()

    def to_json(self, *, indent: int | None = None) -> str:
        """Return a JSON string representation.

        Args:
            indent: JSON indentation level; ``None`` for compact output.
        """
        return self.model_dump_json(indent=indent)

    # ------------------------------------------------------------------
    # Explain back-ref
    # ------------------------------------------------------------------

    def explain(
        self,
        *,
        verbosity: Literal["minimal", "standard", "full"] | Verbosity = "standard",
    ) -> Scorecard:
        """Explain the original decision, replaying ordinary queries with tracing.

        Overrides, invalid input, explicit code lookups, and errors use their
        recorded outcome. Ordinary queries replay with the original options,
        except that a timed call replays without a time budget. Custom matchers
        are not asked again, because the result keeps their answers.
        A bulk display value selected by ``on_ambiguous="best"`` explains the
        underlying ambiguous decision. When ``min_tier``, ``prefer_types`` or
        ``PreferTypes`` changed the outcome, the scorecard describes the decision
        the rule was applied to, and ``applied_rules`` says what the rule did.
        For a ``bulk()`` row before the first date of a group in ``parent_ids``,
        ``applied_rules`` names the group and the date. When the reasons
        include ``filtered_by_constraint``, it names the filters that removed
        candidates of the built-in search. A lookup with ``from_system=`` names none.

        Args:
            verbosity: Scorecard detail level.  Accepts the ``Verbosity`` enum
                or its string equivalents ``"minimal"``, ``"standard"``,
                ``"full"``.  Defaults to ``"standard"``.

        Returns:
            A :class:`~resolvekit.core.explain.scorecard.Scorecard` describing
            how the pipeline arrived at this result.

        Raises:
            ExplainNotAvailableError: When the result is detached (no live
                resolver back-ref).  Construct via a live resolver to obtain
                an explainable result. Also raised when the replay reaches a
                different decision.
        """
        from resolvekit.core.errors_base import ExplainNotAvailableError
        from resolvekit.core.explain.scorecard import Verbosity as _Verbosity

        ref = self._explainer
        if ref is None:
            raise ExplainNotAvailableError()
        resolver = ref()
        if resolver is None:
            raise ExplainNotAvailableError()

        from resolvekit.core.explain.scorecard import ScorecardBuilder

        if self._raw_decision is not None and self.status is not ResolutionStatus.ERROR:
            card = self._raw_decision.explain(verbosity=verbosity)
            if not self._applied_rules:
                return card
            return card.model_copy(update={"applied_rules": list(self._applied_rules)})
        if isinstance(verbosity, str):
            verbosity = _Verbosity(verbosity)

        if (
            self._explanation_source is not None
            or self.status == ResolutionStatus.ERROR
        ):
            return ScorecardBuilder(verbosity=verbosity).build(
                query=None, result=self, source=self._explanation_source
            )
        if not self.query_text:
            raise ExplainNotAvailableError(hint="the original query was unavailable")

        options: dict[str, Any] = {}
        if self._resolve_timeout is not None:
            # The traced replay is slower than the original call, so it runs
            # unbounded. An infinite budget also overrides the resolver's
            # default timeout.
            options["timeout"] = math.inf
        if self._matcher_answers is not None:
            options["_matcher_answers"] = self._matcher_answers
        explained = resolver.resolve_explained(
            self.query_text,
            domain=list(self._resolve_domain)
            if self._resolve_domain is not None
            else None,
            context=self._resolve_context,
            verbosity=verbosity,
            **options,
        )
        if self._decision_signature() != explained.result._decision_signature():
            raise ExplainNotAvailableError(hint="replay produced a different decision")
        return explained.scorecard

    def _decision_signature(self) -> tuple[object, ...]:
        return (
            self.status,
            self.entity_id,
            self.score,
            self.reasons,
            self.pack_id,
            self.match_tier,
            tuple((c.pack_id, c.entity_id, c.score) for c in self.candidates)
            if self.is_ambiguous
            else (),
        )

    # ------------------------------------------------------------------
    # Status helpers
    # ------------------------------------------------------------------

    @property
    def is_resolved(self) -> bool:
        """True if the resolution succeeded with a single entity."""
        return self.status == ResolutionStatus.RESOLVED

    @property
    def is_ambiguous(self) -> bool:
        """True if multiple plausible entities matched."""
        return self.status == ResolutionStatus.AMBIGUOUS

    @property
    def best_candidate(self) -> CandidateSummary | None:
        """Return the highest-scoring candidate, or None."""
        return self.candidates[0] if self.candidates else None

    def top_candidates(self, n: int = 3) -> tuple[CandidateSummary, ...]:
        """Return the top *n* candidates by score."""
        return self.candidates[:n]

    def _render_refinement_hint(self, hint: RefinementHint) -> str | None:
        """Delegate to explain.result_html.render_refinement_hint."""
        from resolvekit.core.explain.result_html import render_refinement_hint

        return render_refinement_hint(self, hint)

    def _did_you_mean_lines(self) -> str | None:
        """Delegate to explain.result_html.did_you_mean_lines."""
        from resolvekit.core.explain.result_html import did_you_mean_lines

        return did_you_mean_lines(self)

    def _refinement_hint(self) -> str | None:
        """Delegate to explain.result_html.refinement_hint."""
        from resolvekit.core.explain.result_html import refinement_hint

        return refinement_hint(self)

    def _disambiguate_hint(self) -> str | None:
        """Delegate to explain.result_html.disambiguate_hint."""
        from resolvekit.core.explain.result_html import disambiguate_hint

        return disambiguate_hint(self)

    def _repr_html_(self) -> str:
        """Rich HTML rendering for Jupyter notebooks — delegates to explain.result_html."""
        from resolvekit.core.explain.result_html import result_repr_html

        return result_repr_html(self)

    def __repr__(self) -> str:  # explicit by design
        from resolvekit.core.explain.result_html import (
            disambiguate_hint,
            refinement_hint,
        )

        s = self.status.value
        if self.status == ResolutionStatus.RESOLVED:
            return (
                f"ResolutionResult(status='{s}', entity_id='{self.entity_id}', "
                f"score={self.score}, pack_id='{self.pack_id}')"
            )
        if self.status == ResolutionStatus.AMBIGUOUS:
            lines: list[str] = []
            for c in self.candidates[:3]:
                label = c.canonical_name or c.entity_id
                parts: list[str] = [label]
                if c.parent_name:
                    parts.append(c.parent_name)
                elif c.parent_country:
                    parts.append(c.parent_country)
                description = ", ".join(parts)
                score = f" (score={c.score:.2f})" if c.score is not None else ""
                lines.append(f"  {description}{score}")
            hint = disambiguate_hint(self)
            if lines or hint:
                header = "AMBIGUOUS — candidates:"
                body = "\n".join(lines) if lines else "  (no candidate names available)"
                tail = f"\n  try:\n    {hint}" if hint is not None else ""
                return f"{header}\n{body}{tail}"
            n = len(self.candidates)
            return (
                f"ResolutionResult(status='{s}', candidates={n}, "
                f"hint='use .candidates or resolve_id() to surface ambiguity')"
            )
        if self.status == ResolutionStatus.NO_MATCH:
            hint = refinement_hint(self)
            if hint is not None:
                return f"NO_MATCH — try:\n  {hint}"
            return (
                f"ResolutionResult(status='{s}', "
                f"reasons={[r.value for r in self.reasons]})"
            )
        return f"ResolutionResult(status='{s}')"


class ResolutionResultList(list):
    """List of ResolutionResult with Jupyter-friendly display."""

    def __repr__(self) -> str:  # explicit by design
        n = len(self)
        resolved = sum(1 for r in self if r.status == ResolutionStatus.RESOLVED)
        return f"ResolutionResultList({n} results, {resolved} resolved)"

    def _repr_html_(self) -> str:  # explicit by design
        """Rich HTML rendering for Jupyter notebooks — delegates to explain.result_html."""
        from resolvekit.core.explain.result_html import result_list_repr_html

        return result_list_repr_html(self)

    @property
    def resolved(self) -> ResolutionResultList:
        return ResolutionResultList(
            r for r in self if r.status == ResolutionStatus.RESOLVED
        )

    @property
    def entity_ids(self) -> list[str | None]:
        return [r.entity_id for r in self]

    @property
    def statuses(self) -> list[ResolutionStatus]:
        return [r.status for r in self]
