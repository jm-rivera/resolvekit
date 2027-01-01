"""Scorecard data models and the builder that explains a resolution result."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any, override

from pydantic import BaseModel, ConfigDict, Field

from resolvekit._core.explain.helpers import filter_rules, source_notes
from resolvekit._core.model import (
    Candidate,
    CandidateEvidence,
    CandidateEvidenceSummary,
    CandidateSummary,
    MatchTier,
    Query,
    ReasonCode,
    ResolutionResult,
    ResolutionStatus,
)

if TYPE_CHECKING:
    from resolvekit._core.explain.events import TraceEvent


# The longest lists that a scorecard holds.
_MAX_ALTERNATIVES = 5
_MAX_EVIDENCE = 6


class Verbosity(StrEnum):
    """How much a scorecard holds. Its values are not case-sensitive.

    Attributes:
        MINIMAL: The decision: the query, status, entity, score, match tier,
            reasons, hints, deciding source, pack, capability answers and applied
            rules.
        STANDARD: Also the sources and evidence text of each candidate, and the
            alternatives.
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


class CandidateScorecard(BaseModel):
    """Per-candidate breakdown in the scorecard.

    At MINIMAL verbosity, it holds only the entity, score and rank.

    Attributes:
        entity_id: Entity identifier
        score: How strong the evidence for this candidate is, from 0 to 1
        rank: Ranking position (1-based)
        sources: How each source contributed
        evidence_text: Short human-readable strings explaining why this
            candidate matched (e.g. "matched canonical name exactly").
            At most 6 entries, ordered by informativeness.
    """

    model_config = ConfigDict(frozen=True)

    entity_id: str = Field(..., min_length=1)
    score: float | None = Field(default=None, ge=0.0, le=1.0)
    rank: int = Field(..., ge=1)
    sources: list[SourceContribution] = Field(default_factory=list)
    evidence_text: list[str] = Field(default_factory=list, max_length=6)


class PipelineTiming(BaseModel):
    """How long the traced replay took.

    Attributes:
        total_ms: Time of the whole replay
    """

    model_config = ConfigDict(frozen=True)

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
        capability_answers: What each capability answered, or that it rejected
            the text or failed
        applied_rules: How ``min_tier``, a type preference or the first date of a
            group changed the outcome. For a result with the reason
            ``filtered_by_constraint``, also the filters that removed candidates
            or the answer of a capability. For a text without a match that is a
            code, but is not read as one, the reason
    """

    model_config = ConfigDict(frozen=True)

    query_text: str = Field(...)
    normalized_text: str = Field(...)
    status: ResolutionStatus = Field(...)
    entity_id: str | None = Field(default=None)
    score: float | None = Field(default=None, ge=0.0, le=1.0)
    match_tier: MatchTier | None = Field(default=None)
    reasons: list[ReasonCode] = Field(default_factory=list)
    primary_source: str | None = Field(default=None)
    winner: CandidateScorecard | None = Field(default=None)
    alternatives: list[CandidateScorecard] = Field(default_factory=list)
    trace_events: list[dict[str, Any]] = Field(default_factory=list)
    timing: PipelineTiming | None = Field(default=None)
    pack_id: str | None = Field(default=None)
    capability_answers: list[str] = Field(default_factory=list)
    applied_rules: list[str] = Field(default_factory=list)

    def as_text(self) -> str:
        """Render the scorecard as plain text."""
        from resolvekit._core.explain import get_renderer

        return get_renderer("text").render(self)

    def as_markdown(self) -> str:
        """Render the scorecard as Markdown."""
        from resolvekit._core.explain import get_renderer

        return get_renderer("markdown").render(self)

    def as_json(self) -> str:
        """Render the scorecard as JSON."""
        from resolvekit._core.explain import get_renderer

        return get_renderer("json").render(self)

    def _repr_html_(self) -> str:
        """Rich HTML rendering for Jupyter notebooks.

        All values are HTML-escaped before interpolation.  Wrapped in a
        per-instance ``rk-scorecard-N`` container with scoped CSS, matching the
        other ``_repr_html_`` renderers.
        """
        from resolvekit._core.explain.renderers import header_fields
        from resolvekit._core.explain.result_html import status_badge_html
        from resolvekit._core.model._repr import escape, scoped_table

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
        total_ms: float | None = None,
    ) -> Scorecard:
        """Build a scorecard from resolution result.

        Args:
            query: The original query
            result: The resolution result
            trace_events: Optional trace events. They name the filters that
                removed candidates, and FULL verbosity lists them
            candidates: Optional full candidate list for detailed breakdown
            pack_id: Optional domain pack identifier
            total_ms: How long the traced search took, for FULL verbosity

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
            if total_ms is not None:
                timing = PipelineTiming(total_ms=total_ms)

        applied_rules = [*result._applied_rules, *result._out_of_date]
        if ReasonCode.FILTERED_BY_CONSTRAINT in result.reasons:
            applied_rules += filter_rules(trace_events or (), removed="candidates")
        if result.status is ResolutionStatus.NO_MATCH:
            applied_rules += source_notes(trace_events or ())

        answers = result._capability_answers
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
            query_text=query._typed_text if query else result.query_text or "",
            normalized_text=normalized_text,
            status=result.status,
            entity_id=result.entity_id,
            score=result.score,
            match_tier=result.match_tier,
            reasons=list(result.reasons),
            primary_source=primary_source,
            winner=winner,
            alternatives=alternatives,
            trace_events=events_data,
            timing=timing,
            pack_id=winner_pack_id,
            capability_answers=answers.describe() if answers is not None else [],
            applied_rules=applied_rules,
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
        sources, evidence_text = self._describe(result, full_candidate, summary)

        return CandidateScorecard(
            entity_id=entity_id,
            score=result.score,
            rank=1,
            sources=sources,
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
            sources, evidence_text = self._describe(result, full_candidate, summary)

            alternatives.append(
                CandidateScorecard(
                    entity_id=summary.entity_id,
                    score=summary.score,
                    rank=rank,
                    sources=sources,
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
        from resolvekit._core.engine.tier_utils import deciding_evidence

        if (
            summary
            and summary.match_tier is MatchTier.SUGGESTED
            and summary.top_evidence
        ):
            # A reranker can choose a candidate that a stored name found.
            return summary.top_evidence[0].source_name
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

    def _describe(
        self,
        result: ResolutionResult,
        full_candidate: Candidate | None,
        summary: CandidateSummary | None,
    ) -> tuple[list[SourceContribution], list[str]]:
        """Return what found a candidate, and why it matched in words.

        A summary has less than a full candidate, and is used if there is no other.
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
            built_in = (
                ev
                for ev in full_candidate.sources
                if not _is_capability_answer(ev, result)
            )
            text = [
                line
                for ev in built_in
                if (line := _say_match(ev.match_tier, ev.matched_value))
            ]
            return sources, [*text, *full_candidate._notes][:_MAX_EVIDENCE]

        if summary:
            sources = [
                SourceContribution(
                    name=ev.source_name,
                    matched_field=ev.matched_field,
                    matched_value=ev.matched_value,
                )
                for ev in summary.top_evidence
            ]
            if any(_is_capability_answer(ev, result) for ev in summary.top_evidence):
                return sources, []
            line = _say_match(summary.match_tier, summary.matched_name)
            return sources, [line] if line else []

        return [], []


def _say_match(tier: MatchTier | None, name: str | None) -> str | None:
    """Say what the text matched, if a code, a name or a correction did."""
    if tier is MatchTier.EXACT_CODE:
        return "matched code exactly"
    if tier is MatchTier.EXACT_NAME:
        return f'matched name "{name}" exactly' if name else "matched name exactly"
    if tier is MatchTier.FUZZY and name:
        return f'Spelling corrected to "{name}"'
    return None


def _is_capability_answer(
    evidence: CandidateEvidence | CandidateEvidenceSummary, result: ResolutionResult
) -> bool:
    """Whether a custom capability gave this evidence.

    The name it gives belongs to the entity, but is not the text of the query.
    """
    answers = result._capability_answers
    return answers is not None and any(
        evidence.source_name == answer.capability
        and (evidence.matched_field, evidence.matched_value) == answer.reference
        for answer in answers.answers
    )
