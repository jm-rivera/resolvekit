"""Render a Scorecard as text, Markdown, or JSON."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Literal, NamedTuple

from resolvekit.core.model import ResolutionStatus

if TYPE_CHECKING:
    from resolvekit.core.explain.scorecard import CandidateScorecard, Scorecard


class HeaderField(NamedTuple):
    """One line of the header that every readable form of a scorecard starts with.

    Attributes:
        label: Name of the field.
        values: Its values as text.
        kind: How to format the values. ``code`` is an identifier or enum value.
    """

    label: str
    values: tuple[str, ...]
    kind: Literal["quoted", "status", "code", "plain"]


def header_fields(scorecard: Scorecard) -> list[HeaderField]:
    """Return the header of *scorecard*, without the fields that have no value.

    The confidence without an entity is that of a candidate, so it is left out.
    """
    normalized = scorecard.normalized_text
    if normalized == scorecard.query_text:
        normalized = ""
    confidence = scorecard.confidence if scorecard.entity_id else None
    tier = scorecard.match_tier
    fields = [
        HeaderField("Query", (scorecard.query_text,), "quoted"),
        HeaderField("Normalized", _present(normalized), "quoted"),
        HeaderField("Status", (scorecard.status.value,), "status"),
        HeaderField("Entity", _present(scorecard.entity_id), "code"),
        HeaderField(
            "Confidence",
            () if confidence is None else (f"{confidence * 100:.1f}%",),
            "plain",
        ),
        HeaderField("Reasons", tuple(map(str, scorecard.reasons)), "code"),
        HeaderField("Matcher Answers", tuple(scorecard.matcher_answers), "code"),
        *(
            HeaderField("Rule Applied", (rule,), "plain")
            for rule in scorecard.applied_rules
        ),
        HeaderField("Primary Source", _present(scorecard.primary_source), "code"),
        HeaderField("Pack", _present(scorecard.pack_id), "code"),
        HeaderField("Match Tier", () if tier is None else (tier.value,), "code"),
        HeaderField(
            "Refinement Hints", tuple(map(str, scorecard.refinement_hints)), "code"
        ),
    ]
    return [field for field in fields if field.values]


def _markdown(value: str, *, code: bool = False) -> str:
    """Return *value* as Markdown on one line, literally or as a code span."""
    value = re.sub(r"\s*[\r\n]+\s*", " ", value)
    if not code:
        # An underscore inside a word is already literal.
        return re.sub(r"[\\`*\[\]<>|~&]|(?<![^\W_])_|_(?![^\W_])", r"\\\g<0>", value)
    fence = "`" * (max(map(len, re.findall("`+", value)), default=0) + 1)
    pad = " " if value.startswith("`") or value.endswith("`") else ""
    return f"{fence}{pad}{value}{pad}{fence}"


def _present(value: str | None) -> tuple[str, ...]:
    return (value,) if value else ()


class ScorecardRenderer(ABC):
    """Abstract base for scorecard renderers."""

    @abstractmethod
    def render(self, scorecard: Scorecard) -> str:
        """Render a scorecard to string output.

        Args:
            scorecard: The scorecard to render

        Returns:
            Formatted string representation
        """
        ...


class TextRenderer(ScorecardRenderer):
    """Plain text renderer for terminal/logging output."""

    def render(self, scorecard: Scorecard) -> str:
        """Render scorecard as plain text."""
        lines: list[str] = []

        lines.append("Resolution Scorecard")
        lines.append("=" * 60)

        for header in header_fields(scorecard):
            value = ", ".join(header.values)
            if header.kind == "quoted":
                value = f'"{value}"'
            elif header.kind == "status":
                value = value.upper()
            lines.append(f"{header.label}: {value}")

        if scorecard.winner:
            details: list[str] = []
            self._render_candidate_details(scorecard.winner, details, indent=2)
            if details:
                lines += ["", "Match Details:", "-" * 40, *details]

        self._render_alternatives(scorecard, lines)

        self._render_trace_events(scorecard, lines)

        self._render_timing(scorecard, lines)

        return "\n".join(lines)

    def _render_alternatives(self, scorecard: Scorecard, lines: list[str]) -> None:
        """Render alternatives section."""
        if not scorecard.alternatives:
            return
        lines.append("")
        lines.append(f"Alternatives ({len(scorecard.alternatives)}):")
        lines.append("-" * 40)
        for alt in scorecard.alternatives:
            conf_str = (
                f" (confidence: {alt.confidence * 100:.1f}%)"
                if alt.confidence is not None
                else ""
            )
            lines.append(f"  {alt.rank}. {alt.entity_id}{conf_str}")

    def _render_trace_events(self, scorecard: Scorecard, lines: list[str]) -> None:
        """Render trace events section."""
        if not scorecard.trace_events:
            return
        lines.append("")
        lines.append(f"Trace Events ({len(scorecard.trace_events)}):")
        lines.append("-" * 40)
        for event in scorecard.trace_events:
            source_str = f" [{event.get('source')}]" if event.get("source") else ""
            lines.append(f"  - {event.get('event_type')}{source_str}")

    def _render_timing(self, scorecard: Scorecard, lines: list[str]) -> None:
        """Render timing section."""
        if not scorecard.timing or scorecard.timing.total_ms is None:
            return
        lines.append("")
        lines.append("Timing:")
        lines.append("-" * 40)
        timing = scorecard.timing
        if timing.generation_ms is not None:
            lines.append(f"  Generation: {timing.generation_ms:.2f}ms")
        if timing.constraints_ms is not None:
            lines.append(f"  Constraints: {timing.constraints_ms:.2f}ms")
        if timing.features_ms is not None:
            lines.append(f"  Features: {timing.features_ms:.2f}ms")
        if timing.scoring_ms is not None:
            lines.append(f"  Scoring: {timing.scoring_ms:.2f}ms")
        if timing.decision_ms is not None:
            lines.append(f"  Decision: {timing.decision_ms:.2f}ms")
        lines.append(f"  Total: {timing.total_ms:.2f}ms")

    def _render_candidate_details(
        self, candidate: CandidateScorecard, lines: list[str], indent: int = 0
    ) -> None:
        """Render detailed candidate information."""
        prefix = " " * indent

        if candidate.sources:
            lines.append(f"{prefix}Sources:")
            for src in candidate.sources:
                field_str = f" on {src.matched_field}" if src.matched_field else ""
                score_str = (
                    f" (score: {src.score:.3f})" if src.score is not None else ""
                )
                lines.append(f"{prefix}  - {src.name}{field_str}{score_str}")
                if src.matched_value:
                    lines.append(f'{prefix}    matched "{src.matched_value}"')

        if candidate.key_features:
            lines.append(f"{prefix}Key Features:")
            for key, value in candidate.key_features.items():
                if isinstance(value, bool):
                    display_value = "Yes" if value else "No"
                elif isinstance(value, float):
                    display_value = f"{value:.3f}"
                else:
                    display_value = str(value)
                lines.append(f"{prefix}  {key}: {display_value}")

        if candidate.evidence_text:
            lines.append(f"{prefix}Why this match:")
            for evidence in candidate.evidence_text:
                lines.append(f"{prefix}  - {evidence}")

        if candidate.constraints:
            lines.append(f"{prefix}Constraints:")
            for con in candidate.constraints:
                status = "PASS" if con.passed else "FAIL"
                reason_str = f" - {con.reason}" if con.reason and not con.passed else ""
                lines.append(f"{prefix}  {con.name}: {status}{reason_str}")


class MarkdownRenderer(ScorecardRenderer):
    """Markdown renderer for documentation/reports."""

    def render(self, scorecard: Scorecard) -> str:
        """Render scorecard as Markdown."""
        lines: list[str] = []

        lines.append("# Resolution Scorecard")
        lines.append("")

        status_emoji = {
            ResolutionStatus.RESOLVED: ":white_check_mark:",
            ResolutionStatus.AMBIGUOUS: ":warning:",
            ResolutionStatus.NO_MATCH: ":x:",
            ResolutionStatus.ERROR: ":boom:",
        }
        for header in header_fields(scorecard):
            value = ", ".join(
                _markdown(v, code=header.kind == "code") for v in header.values
            )
            if header.kind == "quoted":
                value = f'"{value}"'
            elif header.kind == "status":
                value = f"{status_emoji[scorecard.status]} {value.upper()}"
            lines.append(f"- **{header.label}:** {value}")
        lines.append("")

        if scorecard.winner:
            details: list[str] = []
            self._render_candidate_markdown(scorecard.winner, details)
            if details:
                lines += ["## Match Details", "", *details]

        if scorecard.alternatives:
            lines.append(f"## Alternatives ({len(scorecard.alternatives)})")
            lines.append("")
            lines.append("| Rank | Entity | Confidence |")
            lines.append("|------|--------|------------|")
            for alt in scorecard.alternatives:
                conf_str = (
                    f"{alt.confidence * 100:.1f}%"
                    if alt.confidence is not None
                    else "-"
                )
                lines.append(f"| {alt.rank} | `{alt.entity_id}` | {conf_str} |")
            lines.append("")

        if scorecard.trace_events:
            lines.append(f"## Trace Events ({len(scorecard.trace_events)})")
            lines.append("")
            for event in scorecard.trace_events:
                source_str = (
                    f" (`{event.get('source')}`)" if event.get("source") else ""
                )
                lines.append(f"- **{event.get('event_type')}**{source_str}")
            lines.append("")

        return "\n".join(lines)

    def _render_candidate_markdown(
        self, candidate: CandidateScorecard, lines: list[str]
    ) -> None:
        """Render candidate details as Markdown."""
        if candidate.sources:
            lines.append("### Sources")
            lines.append("")
            for src in candidate.sources:
                field_str = (
                    f" on {_markdown(src.matched_field, code=True)}"
                    if src.matched_field
                    else ""
                )
                score_str = (
                    f" (score: {src.score:.3f})" if src.score is not None else ""
                )
                value_str = (
                    f' matched "{_markdown(src.matched_value)}"'
                    if src.matched_value
                    else ""
                )
                name = _markdown(src.name, code=True)
                lines.append(f"- {name}{field_str}{score_str}{value_str}")
            lines.append("")

        if candidate.key_features:
            lines.append("### Key Features")
            lines.append("")
            lines.append("| Feature | Value |")
            lines.append("|---------|-------|")
            for key, value in candidate.key_features.items():
                if isinstance(value, bool):
                    display_value = ":white_check_mark:" if value else ":x:"
                elif isinstance(value, float):
                    display_value = f"{value:.3f}"
                else:
                    display_value = str(value)
                lines.append(f"| `{key}` | {display_value} |")
            lines.append("")

        if candidate.evidence_text:
            lines.append("### Why this match")
            lines.append("")
            for evidence in candidate.evidence_text:
                lines.append(f"- {_markdown(evidence)}")
            lines.append("")

        if candidate.constraints:
            lines.append("### Constraints")
            lines.append("")
            lines.append("| Constraint | Status | Notes |")
            lines.append("|------------|--------|-------|")
            for con in candidate.constraints:
                status = ":white_check_mark: PASS" if con.passed else ":x: FAIL"
                reason = con.reason or "-"
                lines.append(f"| `{con.name}` | {status} | {reason} |")
            lines.append("")


class JSONRenderer(ScorecardRenderer):
    """JSON renderer for programmatic consumption."""

    def __init__(self, indent: int | None = 2) -> None:
        """Initialize JSON renderer.

        Args:
            indent: JSON indentation (None for compact)
        """
        self._indent = indent

    def render(self, scorecard: Scorecard) -> str:
        """Render scorecard as JSON."""
        data = scorecard.model_dump(mode="json")
        return json.dumps(data, indent=self._indent)


def get_renderer(format: str = "text") -> ScorecardRenderer:
    """Return the renderer for a format name.

    Args:
        format: Output format ("text", "markdown", "json")

    Returns:
        Appropriate renderer instance

    Raises:
        ValueError: If format is unknown
    """
    renderers: dict[str, type[ScorecardRenderer]] = {
        "text": TextRenderer,
        "markdown": MarkdownRenderer,
        "md": MarkdownRenderer,
        "json": JSONRenderer,
    }

    renderer_class = renderers.get(format.lower())
    if renderer_class is None:
        valid = ", ".join(sorted(renderers.keys()))
        raise ValueError(f"Unknown format '{format}'. Valid formats: {valid}")

    return renderer_class()
