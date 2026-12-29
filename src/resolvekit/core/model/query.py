"""Query and Context models for resolution requests."""

from datetime import date
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from resolvekit.core.renamed import reject_renamed_types


class NormalizedText(BaseModel):
    """Normalized text with original preserved.

    Value object that holds both the original input text and its
    normalized form for matching.
    """

    model_config = ConfigDict(frozen=True)

    original: str = Field(..., min_length=1, description="Original input text")
    normalized: str = Field(
        ..., min_length=1, description="Normalized text for matching"
    )


class Query(BaseModel):
    """A resolution query.

    Attributes:
        raw_text: The original input text to resolve
        normalized: Normalized form produced by normalization step
        domains: Optional set of domain types to search (e.g., {"geo", "org"})
        query_id: Unique identifier for this query (auto-generated)
    """

    model_config = ConfigDict(frozen=True)

    raw_text: str = Field(..., min_length=1, description="Original input text")
    normalized: NormalizedText = Field(..., description="Normalized text")
    domains: frozenset[str] | None = Field(
        default=None, description="Optional domain types to search"
    )
    query_id: str = Field(
        default_factory=lambda: str(uuid4()),
        description="Unique query identifier for tracing",
    )


class ResolutionContext(BaseModel):
    """Domain-agnostic context for resolution.

    Provides hints and constraints that domain packs interpret.
    Keep this small and stable - domain-specific logic belongs in packs.

    Attributes:
        as_of: Point-in-time for temporal validity checks
        entity_types: Entity type hints (e.g., {"geo.country", "geo.admin1"})
        parent_ids: IDs of containers. A group, a region or a container in your own
            data can also be given by its name
        country: ISO 3166-1 country code hint — alpha-2 or alpha-3 (useful for geo + org)
        languages: Preferred languages for name matching
        attributes: Escape hatch for domain-specific attributes (use sparingly)
    """

    model_config = ConfigDict(frozen=True)

    as_of: date | None = Field(default=None, description="Point-in-time for validity")
    entity_types: frozenset[str] | None = Field(
        default=None, description="Entity type hints"
    )
    parent_ids: list[str] | None = Field(
        default=None, description="Parent/container entity hints"
    )
    country: str | None = Field(
        default=None,
        description=(
            "ISO 3166-1 country code hint — alpha-2 (e.g. 'US') or"
            " alpha-3 (e.g. 'USA'). Stored uppercased; length disambiguates the form."
            " Accepts the country itself and the places inside it."
        ),
    )
    languages: list[str] | None = Field(default=None, description="Preferred languages")
    attributes: dict[str, str | int | float | bool] = Field(
        default_factory=dict, description="Domain-specific attributes (escape hatch)"
    )

    @field_validator("entity_types", mode="before")
    @classmethod
    def _reject_bare_string_entity_types(cls, value: Any) -> Any:
        # A plain str is iterable, so frozenset[str] would silently accept it
        # as a set of characters. Force callers to pass a collection.
        if isinstance(value, str):
            raise ValueError(
                "entity_types must be a collection of strings, not a single string"
            )
        return value

    @field_validator("entity_types")
    @classmethod
    def _reject_renamed_entity_types(
        cls, value: frozenset[str] | None
    ) -> frozenset[str] | None:
        reject_renamed_types(value or (), argument="entity_types")
        return value

    @field_validator("country", mode="before")
    @classmethod
    def _validate_country(cls, value: Any) -> Any:
        if value is None:
            return value
        if not isinstance(value, str):
            raise ValueError("country must be a string")
        if not value.isalpha():
            raise ValueError(
                f"country must be an ISO 3166-1 alpha-2 or alpha-3 code"
                f" (two or three letters), got {value!r}"
            )
        if len(value) in (2, 3):
            return value.upper()
        raise ValueError(
            f"country must be an ISO 3166-1 alpha-2 or alpha-3 code"
            f" (two or three letters), got {value!r}"
        )

    def _cache_key(self) -> tuple:  # type: ignore[type-arg]
        """Return a stable, content-based hashable key for dedup and cache keying.

        Used by the query cache and per-row bulk deduplication
        instead of ``id(self)`` so that two structurally-equal ``ResolutionContext``
        objects share the same cache entry — which is required for per-row bulk
        context where a fresh instance is constructed for each unique row signature.

        Cost: O(|attributes|) — one ``sorted()`` on the small ``attributes`` dict.
        All other fields are scalars or short frozensets already on the model.
        """
        return (
            self.as_of,
            self.entity_types,
            tuple(self.parent_ids) if self.parent_ids is not None else (),
            self.country,
            tuple(self.languages) if self.languages is not None else (),
            tuple(
                (key, type(value), value)
                for key, value in sorted(self.attributes.items())
            ),
        )

    def replace(self, **updates: Any) -> "ResolutionContext":
        """Return a new ResolutionContext with the specified fields replaced.

        Runs full validation on *updates* and returns an independent instance
        whose mutable fields are deep-copied from the source.
        """
        data = self.model_dump()
        data.update(updates)
        return type(self).model_validate(data)


class _SpanContext(ResolutionContext):
    """The detecting pack owns a mention, even when its types overlap another pack.

    Keep that scope through caching and explanation replay without exposing
    an extra public routing option.
    """

    detected_pack: str = Field(exclude=True)
    # The stored names, normalized, that the text spells without their accents.
    detected_names: tuple[str, ...] = Field(default=(), exclude=True)

    def _cache_key(self) -> tuple:
        return (*super()._cache_key(), self.detected_pack, self.detected_names)
