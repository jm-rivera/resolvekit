"""Candidate and evidence models for resolution pipeline."""

from pydantic import BaseModel, ConfigDict, Field

from resolvekit._core.model.result import MatchTier


class CandidateEvidence(BaseModel):
    """What the built-in matching, or a capability, found for a record.

    Attributes:
        entity_id: Entity this evidence belongs to
        source_name: The tier of a built-in match, such as "exact_code", or a capability
        raw_score: Source-native score (if applicable)
        rank: Position in source's result list (1-based, if applicable)
        matched_field: Which field matched (e.g., "code.iso2", "name.canonical")
        matched_value: The value that matched (for trace; not always returned to user)
        signals: Numbers that describe the match, such as the letters corrected
        match_tier: Kind of match this evidence is
    """

    model_config = ConfigDict(frozen=True)

    entity_id: str = Field(..., min_length=1, description="Resolved entity ID")
    source_name: str = Field(..., min_length=1)
    raw_score: float | None = Field(default=None)
    rank: int | None = Field(default=None, ge=1)
    matched_field: str | None = Field(default=None)
    matched_value: str | None = Field(default=None)
    signals: dict[str, float] = Field(default_factory=dict)
    match_tier: MatchTier


class ScoreSummary(BaseModel):
    """Scoring information for a candidate.

    Attributes:
        raw_score: Score from the scorer (pre-calibration)
        calibrated_score: Calibrated probability (0-1)
    """

    model_config = ConfigDict(frozen=True)

    raw_score: float = Field(..., description="Uncalibrated model score (unbounded)")
    calibrated_score: float = Field(..., ge=0.0, le=1.0)


class Candidate(BaseModel):
    """A record that the text may name, with what was found for it.

    Attributes:
        entity_id: The record.
        sources: What the built-in matching and the capabilities found for it.
        scores: Its scores before and after calibration.
    """

    # Runtime attribution stays outside Pydantic's fields and private state,
    # which participate in equality and serialization.
    __slots__ = ("_differences", "_producing_pack_id")

    model_config = ConfigDict(frozen=False)

    entity_id: str = Field(..., min_length=1)
    sources: list[CandidateEvidence] = Field(..., min_length=1)
    scores: ScoreSummary

    @property
    def _origin_pack_id(self) -> str | None:
        return getattr(self, "_producing_pack_id", None)

    def _set_origin_pack_id(self, pack_id: str) -> None:
        object.__setattr__(self, "_producing_pack_id", pack_id)

    @property
    def _notes(self) -> tuple[str, ...]:
        """How the text differs from the matched name, and why that rules it out."""
        return getattr(self, "_differences", ())

    def _set_notes(self, notes: tuple[str, ...]) -> None:
        object.__setattr__(self, "_differences", notes)
