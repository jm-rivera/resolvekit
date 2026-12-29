"""Scorecard data models and the builder that explains a resolution result."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, override

from pydantic import BaseModel, ConfigDict, Field

from resolvekit.core.explain.events import EventType
from resolvekit.core.explain.feature_text import describe_features
from resolvekit.core.model import (
    Candidate,
    CandidateEvidence,
    CandidateEvidenceSummary,
    CandidateSummary,
    MatchTier,
    Query,
    ReasonCode,
    RefinementHint,
    ResolutionResult,
    ResolutionStatus,
)

if TYPE_CHECKING:
    from resolvekit.core.explain.events import TraceEvent


# The longest lists that a scorecard holds.
_MAX_ALTERNATIVES = 5
_MAX_FEATURES = 8


class Verbosity(StrEnum):
    """How much a scorecard holds. Its values are not case-sensitive.

    Attributes:
        MINIMAL: The decision: the query, status, entity, score, match tier,
            reasons, hints, deciding source, pack, matcher answers and applied
            rules.
        STANDARD: Also the sources, constraints, features and evidence text of
            each candidate, and the alternatives.
        FULL: Also the trace events and timing.
    """

    MINIMAL = "minimal"
    STANDARD = "standard"
    FULL = "full"

    @classmethod
    @override
    def _missing_(cls, value: object) -> Verbosity:
        if isinstance(value, str):
            for member in cls:
                if member.value == value.lower():
                    return member
        valid = ", ".join(f'"{member}"' for member in cls)
        raise ValueError(f"Invalid verbosity {value!r}; expected one of {valid}")


class SourceContribution(BaseModel):
    """How a source contributed to a candidate match.

    Attributes:
        name: Source name (e.g., "geo_exact_name", "fts")
        matched_field: Field that matched (e.g., "name.canonical")
        matched_value: The value that was matched (e.g., the FTS query term or alias)
        score: Source-specific score
        signals: Additional signals from this source
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(..., min_length=1)
    matched_field: str | None = Field(default=None)
    matched_value: str | None = Field(default=None)
    score: float | None = Field(default=None)
    signals: dict[str, float] = Field(default_factory=dict)


class ConstraintSummary(BaseModel):
    """Summary of a constraint check.

    Attributes:
        name: Constraint name
        passed: Whether constraint passed
        severity: "hard" or "soft"
        reason: Explanation if failed
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(..., min_length=1)
    passed: bool | None = Field(default=None)
    severity: str = Field(default="soft")
    reason: str | None = Field(default=None)


class CandidateScorecard(BaseModel):
    """Per-candidate breakdown in the scorecard.

    At MINIMAL verbosity, it holds only the entity, score and rank.

    Attributes:
        entity_id: Entity identifier
        score: How strong the evidence for this candidate is, from 0 to 1
        rank: Ranking position (1-based)
        sources: How each source contributed
        constraints: Constraint check results
        key_features: Selected informative features
        evidence_text: Short human-readable strings explaining why this
            candidate matched (e.g. "matched canonical name exactly").
            At most 6 entries, ordered by informativeness.
    """

    model_config = ConfigDict(frozen=True)

    entity_id: str = Field(..., min_length=1)
    score: float | None = Field(default=None, ge=0.0, le=1.0)
    rank: int = Field(..., ge=1)
    sources: list[SourceContribution] = Field(default_factory=list)
    constraints: list[ConstraintSummary] = Field(default_factory=list)
    key_features: dict[str, Any] = Field(default_factory=dict)
    evidence_text: list[str] = Field(default_factory=list, max_length=6)


class PipelineTiming(BaseModel):
    """Timing breakdown for pipeline stages.

    Attributes:
        generation_ms: Candidate generation time
        constraints_ms: Constraint application time
        features_ms: Feature extraction time
        scoring_ms: Scoring time
        decision_ms: Decision making time
        total_ms: Total pipeline time
    """

    model_config = ConfigDict(frozen=True)

    generation_ms: float | None = Field(default=None, ge=0.0)
    constraints_ms: float | None = Field(default=None, ge=0.0)
    features_ms: float | None = Field(default=None, ge=0.0)
    scoring_ms: float | None = Field(default=None, ge=0.0)
    decision_ms: float | None = Field(default=None, ge=0.0)
    total_ms: float | None = Field(default=None, ge=0.0)


class Scorecard(BaseModel):
    """Top-level scorecard for a resolution result.

    Provides a structured explanation of how resolution proceeded
    at different verbosity levels.

    Attributes:
        query_text: Original query text
        normalized_text: Normalized query text
        status: Resolution status
        entity_id: Resolved entity (if any)
        score: How strong the evidence for the entity is, from 0 to 1. Without an
            entity, that of the closest candidate, or None
        reasons: Reason codes explaining the result
        primary_source: Source of the evidence that decided the match
        winner: Detailed scorecard for winning candidate
        alternatives: Scorecards for alternative candidates (not at MINIMAL
            verbosity)
        trace_events: Raw trace events (FULL verbosity only)
        timing: Pipeline timing breakdown (FULL verbosity only)
        pack_id: Domain pack that handled the query
        matcher_answers: What each custom matcher answered, or that it rejected
            the text or failed
        applied_rules: How ``min_tier``, a type preference or the first date of a
            group changed the outcome. For a result with the reason
            ``filtered_by_constraint``, also the filters that removed candidates
            of the built-in search. A lookup with ``from_system=`` names none
    """

    model_config = ConfigDict(frozen=True)

    query_text: str = Field(...)
    normalized_text: str = Field(...)
    status: ResolutionStatus = Field(...)
    entity_id: str | None = Field(default=None)
    score: float | None = Field(default=None, ge=0.0, le=1.0)
    match_tier: MatchTier | None = Field(default=None)
    reasons: list[ReasonCode] = Field(default_factory=list)
    refinement_hints: list[RefinementHint] = Field(default_factory=list)
    primary_source: str | None = Field(default=None)
    winner: CandidateScorecard | None = Field(default=None)
    alternatives: list[CandidateScorecard] = Field(default_factory=list)
    trace_events: list[dict[str, Any]] = Field(default_factory=list)
    timing: PipelineTiming | None = Field(default=None)
    pack_id: str | None = Field(default=None)
    matcher_answers: list[str] = Field(default_factory=list)
    applied_rules: list[str] = Field(default_factory=list)

    def as_text(self) -> str:
        """Render the scorecard as plain text."""
        from resolvekit.core.explain import get_renderer

        return get_renderer("text").render(self)

    def as_markdown(self) -> str:
        """Render the scorecard as Markdown."""
        from resolvekit.core.explain import get_renderer

        return get_renderer("markdown").render(self)

    def as_json(self) -> str:
        """Render the scorecard as JSON."""
        from resolvekit.core.explain import get_renderer

        return get_renderer("json").render(self)

    def _repr_html_(self) -> str:
        """Rich HTML rendering for Jupyter notebooks.

        All values are HTML-escaped before interpolation.  Wrapped in a
        per-instance ``rk-scorecard-N`` container with scoped CSS, matching the
        other ``_repr_html_`` renderers.
        """
        from resolvekit.core.explain.renderers import header_fields
        from resolvekit.core.explain.result_html import status_badge_html
        from resolvekit.core.model._repr import escape, scoped_table

        rows: list[str] = []
        for header in header_fields(self):
            if header.kind == "status":
                value = status_badge_html(self.status)
            elif header.kind == "code":
                value = ", ".join(f"<code>{escape(v)}</code>" for v in header.values)
            else:
                value = escape(", ".join(header.values))
            rows.append(f"<tr><th>{header.label}</th><td>{value}</td></tr>")
        rows_html = "\n".join(rows)
        return scoped_table(
            prefix="rk-scorecard", rows_html=rows_html, css_class="rk-scorecard"
        )

    def __repr__(self) -> str:
        parts: list[str] = [f"Scorecard(status='{self.status.value}'"]
        if self.entity_id:
            parts.append(f"entity_id='{self.entity_id}'")
        if self.score is not None:
            parts.append(f"score={self.score}")
        if self.pack_id:
            parts.append(f"pack_id='{self.pack_id}'")
        return ", ".join(parts) + ")"


class ScorecardBuilder:
    """Builds scorecards from resolution results.

    Extracts relevant information based on verbosity level.
    """

    def __init__(
        self,
        verbosity: Verbosity | str = Verbosity.STANDARD,
    ) -> None:
        """Initialize the builder.

        Args:
            verbosity: A :class:`Verbosity` member or a case-insensitive
                string (``"minimal"``, ``"standard"``, ``"full"``).
        """
        self._verbosity = Verbosity(verbosity)

    def build(
        self,
        query: Query | None,
        result: ResolutionResult,
        trace_events: list[TraceEvent] | None = None,
        candidates: list[Candidate] | None = None,
        pack_id: str | None = None,
        source: str | None = None,
        pack_normalizations: tuple[tuple[str, str], ...] | None = None,
    ) -> Scorecard:
        """Build a scorecard from resolution result.

        Args:
            query: The original query
            result: The resolution result
            trace_events: Optional trace events. They name the filters that
                removed candidates, and FULL verbosity lists them
            candidates: Optional full candidate list for detailed breakdown
            pack_id: Optional domain pack identifier

        Returns:
            Scorecard with appropriate detail level
        """
        winner = None
        alternatives: list[CandidateScorecard] = []
        primary_source = source
        timing = None
        events_data: list[dict[str, Any]] = []

        winner_pack_id = result.pack_id or pack_id
        winner_summary = None
        if (
            result.status == ResolutionStatus.RESOLVED
            and result.entity_id
            and (query is not None or result.candidates or candidates)
        ):
            winner_candidate = self._find_candidate(
                candidates, result, result.entity_id, winner_pack_id, winner_pack_id
            )
            winner_summary = self._find_winner_summary(
                result, result.entity_id, winner_pack_id, candidates
            )
            winner = self._build_winner_scorecard(
                result, result.entity_id, winner_candidate, winner_summary
            )
            primary_source = source or self._derive_primary_source(
                winner_candidate, winner_summary
            )

        if self._verbosity in (Verbosity.STANDARD, Verbosity.FULL):
            alternatives = self._build_alternatives(
                result, candidates, winner_pack_id, winner_summary
            )

        if self._verbosity == Verbosity.FULL:
            if trace_events:
                events_data = [
                    {
                        "event_type": str(e.event_type),
                        "source": e.source,
                        "data": e.data,
                        "timestamp": e.timestamp.isoformat(),
                    }
                    for e in trace_events
                ]
            timing = self._extract_timing(trace_events)

        answers = result._matcher_answers
        normalized_text = query.normalized.normalized if query else ""
        if pack_normalizations is not None:
            by_pack = dict(pack_normalizations)
            forms = set(by_pack.values())
            if winner_pack_id is not None and winner_pack_id in by_pack:
                normalized_text = by_pack[winner_pack_id]
            elif len(forms) == 1:
                normalized_text = next(iter(forms))
            else:
                normalized_text = ""

        return Scorecard(
            query_text=query.raw_text if query else result.query_text or "",
            normalized_text=normalized_text,
            status=result.status,
            entity_id=result.entity_id,
            score=result.score,
            match_tier=result.match_tier,
            reasons=list(result.reasons),
            refinement_hints=list(result.refinement_hints),
            primary_source=primary_source,
            winner=winner,
            alternatives=alternatives,
            trace_events=events_data,
            timing=timing,
            pack_id=winner_pack_id,
            matcher_answers=answers.describe() if answers is not None else [],
            applied_rules=[
                *result._applied_rules,
                *_filter_rules(result, trace_events),
            ],
        )

    def _build_winner_scorecard(
        self,
        result: ResolutionResult,
        entity_id: str,
        full_candidate: Candidate | None,
        summary: CandidateSummary | None,
    ) -> CandidateScorecard:
        """Build scorecard for the winning candidate."""
        if self._verbosity == Verbosity.MINIMAL:
            return CandidateScorecard(entity_id=entity_id, score=result.score, rank=1)
        sources, constraints, key_features, evidence_text = (
            self._extract_candidate_details(result, full_candidate, summary)
        )

        return CandidateScorecard(
            entity_id=entity_id,
            score=result.score,
            rank=1,
            sources=sources,
            constraints=constraints,
            key_features=key_features,
            evidence_text=evidence_text,
        )

    def _build_alternatives(
        self,
        result: ResolutionResult,
        candidates: list[Candidate] | None,
        winner_pack_id: str | None,
        winner_summary: CandidateSummary | None,
    ) -> list[CandidateScorecard]:
        """Build scorecards for alternative candidates."""
        alternatives: list[CandidateScorecard] = []

        for rank, summary in enumerate(result.candidates, start=1):
            if winner_summary is not None and (summary.entity_id, summary.pack_id) == (
                winner_summary.entity_id,
                winner_summary.pack_id,
            ):
                continue
            if len(alternatives) >= _MAX_ALTERNATIVES:
                break

            full_candidate = self._find_candidate(
                candidates, result, summary.entity_id, summary.pack_id, winner_pack_id
            )
            sources, constraints, key_features, evidence_text = (
                self._extract_candidate_details(result, full_candidate, summary)
            )

            alternatives.append(
                CandidateScorecard(
                    entity_id=summary.entity_id,
                    score=summary.score,
                    rank=rank,
                    sources=sources,
                    constraints=constraints,
                    key_features=key_features,
                    evidence_text=evidence_text,
                )
            )

        return alternatives

    def _derive_primary_source(
        self,
        full_candidate: Candidate | None,
        summary: CandidateSummary | None,
    ) -> str | None:
        """Return the source of the evidence that decided the match."""
        # Imported here because core.engine imports this package.
        from resolvekit.core.engine.tier_utils import deciding_evidence

        if full_candidate and (evidence := deciding_evidence(full_candidate)):
            return evidence.source_name
        if summary and summary.top_evidence:
            return summary.top_evidence[0].source_name
        return None

    def _find_candidate(
        self,
        candidates: list[Candidate] | None,
        result: ResolutionResult,
        entity_id: str,
        pack_id: str | None,
        winner_pack_id: str | None,
    ) -> Candidate | None:
        """Prefer the match of this pack, else the only evidence for an uncontested ID."""
        matches = [c for c in candidates or () if c.entity_id == entity_id]
        if pack_id is not None:
            exact = [c for c in matches if c._origin_pack_id == pack_id]
            if len(exact) == 1:
                return exact[0]
        if len(matches) != 1:
            return None

        visible_packs = [
            s.pack_id for s in result.candidates if s.entity_id == entity_id
        ]
        if len(visible_packs) > 1 and None in visible_packs:
            return None
        if result.entity_id == entity_id:
            visible_packs.append(winner_pack_id)
        known_packs = {
            pack
            for pack in (*visible_packs, pack_id, matches[0]._origin_pack_id)
            if pack is not None
        }
        return matches[0] if len(known_packs) <= 1 else None

    def _find_winner_summary(
        self,
        result: ResolutionResult,
        entity_id: str,
        pack_id: str | None,
        candidates: list[Candidate] | None,
    ) -> CandidateSummary | None:
        """Find the winner's own summary when full evidence is unavailable."""
        matches = [s for s in result.candidates if s.entity_id == entity_id]
        if pack_id is not None:
            for summary in matches:
                if summary.pack_id == pack_id:
                    return summary
        if len(matches) != 1:
            return None

        known_packs = {
            c._origin_pack_id
            for c in candidates or ()
            if c.entity_id == entity_id and c._origin_pack_id is not None
        }
        known_packs.update(p for p in (pack_id, matches[0].pack_id) if p is not None)
        return matches[0] if len(known_packs) <= 1 else None

    def _extract_candidate_details(
        self,
        result: ResolutionResult,
        full_candidate: Candidate | None,
        summary: CandidateSummary | None,
    ) -> tuple[
        list[SourceContribution], list[ConstraintSummary], dict[str, Any], list[str]
    ]:
        """Extract source contributions, constraints, features, and evidence text.

        Prefers full candidate data when available, falls back to summary.

        Returns:
            4-tuple of (sources, constraints, key_features, evidence_text).
        """
        if full_candidate:
            sources = [
                SourceContribution(
                    name=ev.source_name,
                    matched_field=ev.matched_field,
                    matched_value=ev.matched_value,
                    score=ev.raw_score,
                    signals=dict(ev.signals),
                )
                for ev in full_candidate.sources
            ]
            constraints = [
                ConstraintSummary(
                    name=co.constraint_name,
                    passed=co.passed,
                    severity=str(co.severity),
                    reason=co.reason,
                )
                for co in full_candidate.constraint_outcomes
            ]
            features_dict = (
                full_candidate.features.to_dict() if full_candidate.features else {}
            )
            key_features = self._extract_key_features(features_dict)
            # Imported here because core.engine imports this package.
            from resolvekit.core.engine.tier_utils import (
                SPELLING_EDITS_SIGNAL,
                is_spelling_correction,
            )

            exact = [
                ev
                for ev in full_candidate.sources
                if ev.match_tier is MatchTier.EXACT_NAME
                and not ev.signals.get(SPELLING_EDITS_SIGNAL)
                and not _is_matcher_answer(ev, result)
            ]
            evidence_text = describe_features(
                features_dict,
                exact_name=bool(exact),
                name=next((ev.matched_value for ev in exact if ev.matched_value), None),
            )
            correction = None
            if is_spelling_correction(full_candidate):
                correction = next(
                    (
                        ev.matched_value
                        for ev in full_candidate.sources
                        if ev.signals.get(SPELLING_EDITS_SIGNAL, 0) > 0
                        and ev.matched_value
                    ),
                    None,
                )
            if correction is not None:
                evidence_text.insert(0, f'Spelling corrected to "{correction}"')
            return sources, constraints, key_features, evidence_text

        if summary:
            sources = [
                SourceContribution(
                    name=ev.source_name,
                    matched_field=ev.matched_field,
                    matched_value=ev.matched_value,
                )
                for ev in summary.top_evidence
            ]
            features_dict = dict(summary.key_features)
            key_features = self._extract_key_features(features_dict)
            # The evidence of a summary has no tier, so it cannot say which name.
            evidence_text = describe_features(
                features_dict,
                exact_name=summary.match_tier is MatchTier.EXACT_NAME
                and not any(
                    _is_matcher_answer(ev, result) for ev in summary.top_evidence
                ),
            )
            return sources, [], key_features, evidence_text

        return [], [], {}, []

    def _extract_key_features(self, features: dict[str, Any]) -> dict[str, Any]:
        """Extract the most informative features.

        Prioritizes:
        - Boolean features that are True
        - High-magnitude floats
        - Non-None values
        """
        if not features:
            return {}

        def informativeness_score(value: Any) -> float:
            if isinstance(value, bool):
                return 10.0 if value else 1.0
            if isinstance(value, int | float):
                return abs(float(value)) + 0.5
            return 0.1

        scored = [
            (key, value, informativeness_score(value))
            for key, value in features.items()
            if key != "schema_version" and value is not None
        ]
        scored.sort(key=lambda x: x[2], reverse=True)

        return {key: value for key, value, _ in scored[:_MAX_FEATURES]}

    def _extract_timing(
        self, trace_events: list[TraceEvent] | None
    ) -> PipelineTiming | None:
        """Extract timing information from trace events.

        Calculates time spans between event types to build a timing breakdown.
        """
        if not trace_events or len(trace_events) < 2:
            return None

        sorted_events = sorted(trace_events, key=lambda e: e.timestamp)
        first_ts = sorted_events[0].timestamp
        last_ts = sorted_events[-1].timestamp
        total_ms = max(0.0, (last_ts - first_ts).total_seconds() * 1000)

        # Event timestamps by phase.
        phases: dict[str, list[datetime]] = {
            "generation": [],
            "constraint": [],
            "features": [],
            "scoring": [],
            "decision": [],
        }

        event_to_phase = {
            EventType.CANDIDATES_GENERATED: "generation",
            EventType.CANDIDATES_MERGED: "generation",
            EventType.CONSTRAINT_APPLIED: "constraint",
            EventType.FEATURES_EXTRACTED: "features",
            EventType.SCORED: "scoring",
            EventType.DECIDED: "decision",
        }

        for event in sorted_events:
            if phase := event_to_phase.get(event.event_type):
                phases[phase].append(event.timestamp)

        def phase_duration_ms(phase_name: str) -> float | None:
            timestamps = phases[phase_name]
            if len(timestamps) < 2:
                return None
            return max(0.0, (timestamps[-1] - timestamps[0]).total_seconds() * 1000)

        # Generation runs from pipeline start to the last generation event.
        generation_ms = None
        if phases["generation"]:
            generation_ms = max(
                0.0, (phases["generation"][-1] - first_ts).total_seconds() * 1000
            )

        # Decision runs from the end of the last phase. Events from concurrent
        # sources interleave, so clamp at 0 to pass PipelineTiming's ge=0 check.
        decision_ms = None
        if phases["decision"]:
            ref_ts = (
                phases["scoring"][-1:]
                or phases["features"][-1:]
                or phases["constraint"][-1:]
                or phases["generation"][-1:]
            )
            if ref_ts:
                decision_ms = max(
                    0.0, (phases["decision"][0] - ref_ts[0]).total_seconds() * 1000
                )

        return PipelineTiming(
            generation_ms=generation_ms,
            constraints_ms=phase_duration_ms("constraint"),
            features_ms=phase_duration_ms("features"),
            scoring_ms=phase_duration_ms("scoring"),
            decision_ms=decision_ms,
            total_ms=total_ms,
        )


def _filter_rules(
    result: ResolutionResult, trace_events: list[TraceEvent] | None
) -> list[str]:
    """Name the filters behind the reason ``filtered_by_constraint``."""
    if ReasonCode.FILTERED_BY_CONSTRAINT not in result.reasons:
        return []
    names = dict.fromkeys(
        event.source
        for event in trace_events or ()
        if event.event_type is EventType.CONSTRAINT_APPLIED
        and event.source is not None
        and event.data.get("filtered")
    )
    if not names:
        return []
    noun = "filter" if len(names) == 1 else "filters"
    return [f"The {noun} {' and '.join(names)} removed candidates."]


def _is_matcher_answer(
    evidence: CandidateEvidence | CandidateEvidenceSummary, result: ResolutionResult
) -> bool:
    """Whether a custom matcher gave this evidence.

    The name it gives belongs to the entity, but is not the text of the query.
    """
    answers = result._matcher_answers
    return answers is not None and any(
        evidence.source_name == answer.matcher
        and (evidence.matched_field, evidence.matched_value) == answer.reference
        for answer in answers.answers
    )
