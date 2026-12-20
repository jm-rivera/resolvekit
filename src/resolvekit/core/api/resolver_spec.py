"""Serializable configuration for opening a resolver."""

from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
    model_validator,
)

from resolvekit.core.api.output_spec import OnMissing, _validate_grammar_only
from resolvekit.core.engine import RoutingMode

DEFAULT_MAX_QUERY_LENGTH = 1000
DEFAULT_CACHE_SIZE = 1024


def _require_ordered_items(value: object) -> object:
    if not isinstance(value, (list, tuple)):
        raise ValueError("use a list or tuple")
    return value


def _check_path(value: object) -> object:
    if isinstance(value, str) and not value.strip():
        raise ValueError("datapack path must not be blank")
    return value


_NonBlankText = Annotated[str, StringConstraints(strict=True, pattern=r"\S")]
_PackPath = Annotated[Path, BeforeValidator(_check_path)]

_OrderedText = Annotated[
    tuple[_NonBlankText, ...],
    Field(min_length=1),
    BeforeValidator(_require_ordered_items),
]
_OrderedPaths = Annotated[
    tuple[_PackPath, ...], Field(min_length=1), BeforeValidator(_require_ordered_items)
]


class ResolverSpec(BaseModel):
    """Immutable JSON configuration for :meth:`Resolver.from_spec`.

    Use ``model_validate()`` or ``model_validate_json()`` to load configuration,
    ``model_dump_json()`` to save it, and ``model_json_schema()`` for its schema.
    Validation checks the configuration only. Module discovery, path checks,
    and output code-system validation happen when opening the resolver.
    """

    model_config = ConfigDict(
        frozen=True, extra="forbid", revalidate_instances="always"
    )

    source: Literal["auto", "lite", "modules", "datapacks"]
    module_ids: _OrderedText | None = Field(
        default=None, description="Required for modules. Optional for lite."
    )
    datapack_paths: _OrderedPaths | None = Field(
        default=None,
        description="Required for datapacks. Relative to the working directory.",
    )
    domains: _OrderedText | None = Field(
        default=None,
        description="Optional domain filter for auto, modules, and datapacks.",
    )
    routing_mode: RoutingMode = RoutingMode.AUTO
    trace: StrictBool = False
    max_query_length: int = Field(default=DEFAULT_MAX_QUERY_LENGTH, strict=True, ge=1)
    cache_size: int = Field(default=DEFAULT_CACHE_SIZE, strict=True, ge=0)
    default_timeout: float | None = Field(
        default=None, strict=True, gt=0, allow_inf_nan=False
    )
    default_to: _NonBlankText | _OrderedText | None = None
    on_missing: OnMissing = "auto"
    warm: StrictBool = True

    @field_validator("default_to")
    @classmethod
    def _validate_output_grammar(
        cls, value: str | tuple[str, ...] | None
    ) -> str | tuple[str, ...] | None:
        _validate_grammar_only(list(value) if isinstance(value, tuple) else value)
        return value

    @model_validator(mode="after")
    def _validate_source(self) -> Self:
        if self.source == "modules" and self.module_ids is None:
            raise ValueError("module_ids is required for source='modules'")
        if self.module_ids is not None and self.source not in {"lite", "modules"}:
            raise ValueError("module_ids requires source='lite' or 'modules'")
        if self.source == "datapacks" and self.datapack_paths is None:
            raise ValueError("datapack_paths is required for source='datapacks'")
        if self.datapack_paths is not None and self.source != "datapacks":
            raise ValueError("datapack_paths requires source='datapacks'")
        if self.domains is not None and self.source == "lite":
            raise ValueError("domains is not available for source='lite'")
        return self
