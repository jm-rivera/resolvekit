"""Shared pipeline constants, errors, and typed stage artifacts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from resolvekit.builder.models import ModuleRecipe
from resolvekit.builder.utils import utc_now_iso
from resolvekit.core.errors_base import ResolverError

if TYPE_CHECKING:
    from resolvekit.builder.pipeline.core import BuildContext

STAGES: tuple[str, ...] = (
    # Stage names in execution order.
    #
    # Adding a new pipeline stage requires THREE coordinated edits:
    #   1. ``STAGES`` (here) — insert the stage name in position.
    #   2. ``STAGE_FUNCTIONS`` in ``core.py`` — map the stage name to its
    #      callable.
    #   3. A ``stage_*`` implementation function in ``stages.py``.
    #
    # On resume, ``run_stage`` (``core.py``) skips a stage marked ``"done"`` in
    #   the run state, so all three edits must be in place before the first run
    #   that should execute the new stage.
    #
    # Conditional 4th edit site:
    #   If the new stage packages a domain artifact whose feature schema differs
    #   from the ``{domain}.features.v1`` default (see ``packaging.py``), also
    #   add an entry to ``FEATURE_SCHEMA_BY_DOMAIN`` below.
    "prepare",
    "discover",
    "extract",
    "normalize",
    "materialize",
    "canonicalize",
    "reconcile",
    "enrich",
    "validate",
    "package",
    "changelog",
)

FEATURE_SCHEMA_BY_DOMAIN = {
    "geo": "geo.features.v1",
    "org": "org.features.v1",
}


class BuildExecutionError(ResolverError, RuntimeError):
    """Raised when one build stage cannot complete successfully."""

    code = "build_execution_error"


@dataclass(frozen=True, slots=True)
class ChunkWorkItem:
    """Single chunk to process in extract/normalize/materialize stages."""

    chunk_id: str
    domain: str


@dataclass(frozen=True, slots=True)
class DomainArtifacts:
    """Produced datapack artifacts and QA status for one domain."""

    domain: str
    datapack_dir: Path
    sqlite_path: Path
    metrics: dict[str, float | int]
    qa_checks: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ReleaseCandidate:
    """Candidate release pending changelog and promotion."""

    recipe: ModuleRecipe
    version: str
    output_path: Path
    domain_artifacts: dict[str, DomainArtifacts]
    # Copy of the datapack this build overwrites, used by the drift gate and the
    # changelog diff. ``None`` on a first build.
    previous_db_path: Path | None


class LastError(BaseModel):
    """Most recent build-stage failure, saved to state.sqlite and build_report.json."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    stage: str
    error_type: str
    message: str
    timestamp: str = Field(default_factory=utc_now_iso)

    # A plain property keeps ``error`` out of model_dump, so state.sqlite does not
    # store it beside error_type and message.
    @property
    def error(self) -> str:
        """The ``error_type: message`` string for build_report.json."""
        return f"{self.error_type}: {self.message}"

    def dump_for_build_report(self) -> dict[str, Any]:
        """Serialize for build_report.json, including ``error``.

        state.sqlite uses ``model_dump(mode='json')``, which leaves it out.
        """
        payload = self.model_dump(mode="json")
        payload["error"] = self.error
        return payload


# ``stage_package`` saves release candidates and ``load_release_candidates``
# reloads them on resume. Plain dicts let RunStateStore.set_meta and get_meta
# round-trip them without a custom encoder.


def _serialize_domain_artifacts(
    artifacts: dict[str, DomainArtifacts],
) -> list[dict[str, Any]]:
    return [
        {
            "domain": a.domain,
            "datapack_dir": str(a.datapack_dir),
            "sqlite_path": str(a.sqlite_path),
            "metrics": dict(a.metrics),
            "qa_checks": dict(a.qa_checks),
        }
        for a in artifacts.values()
    ]


def _deserialize_domain_artifacts(
    rows: list[dict[str, Any]],
) -> dict[str, DomainArtifacts]:
    return {
        row["domain"]: DomainArtifacts(
            domain=row["domain"],
            datapack_dir=Path(row["datapack_dir"]),
            sqlite_path=Path(row["sqlite_path"]),
            metrics=dict(row["metrics"]),
            qa_checks=dict(row["qa_checks"]),
        )
        for row in rows
    }


def serialize_release_candidate(c: ReleaseCandidate) -> dict[str, Any]:
    """Convert a ``ReleaseCandidate`` to a JSON-serializable dict."""
    return {
        "recipe": c.recipe.model_dump(mode="json"),
        "version": c.version,
        "output_path": str(c.output_path),
        "domain_artifacts": _serialize_domain_artifacts(c.domain_artifacts),
        "previous_db_path": str(c.previous_db_path) if c.previous_db_path else None,
    }


def deserialize_release_candidate(data: dict[str, Any]) -> ReleaseCandidate:
    """Reconstruct a ``ReleaseCandidate`` from a serialized dict."""
    return ReleaseCandidate(
        recipe=ModuleRecipe.model_validate(data["recipe"]),
        version=data["version"],
        output_path=Path(data["output_path"]),
        domain_artifacts=_deserialize_domain_artifacts(data["domain_artifacts"]),
        previous_db_path=(
            Path(data["previous_db_path"]) if data.get("previous_db_path") else None
        ),
    )


def load_release_candidates(context: BuildContext) -> list[ReleaseCandidate]:
    """Return release candidates, reloading from persisted state if needed.

    A resumed build skips a ``done`` package stage, so the candidates come from
    the ``"release_candidates"`` meta key. They are also stored on
    ``context.release_candidates`` for later stages.
    """
    if context.release_candidates:
        return context.release_candidates
    raw = context.state.get_meta("release_candidates", default=None)
    if raw is None:
        return []
    candidates = [deserialize_release_candidate(row) for row in raw]
    context.release_candidates = candidates
    return candidates
