"""Scoring artifact loader shared by all packs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from resolvekit._core.engine.interfaces import ScoringModel
    from resolvekit._packs.geo.pack import GeoPack
    from resolvekit._packs.org.pack import OrgPack
    from resolvekit.calibration.models import Calibrator


@dataclass(frozen=True)
class ScoringArtifacts:
    """A pack's optional scoring model + calibrator, either may be None."""

    model: ScoringModel | None = None
    calibrator: Calibrator | None = None


def load_scoring_artifacts(
    *,
    model_path: str | None,
    calibrator_path: str | None,
    pack: GeoPack | OrgPack,
    builtin_domain: str,
) -> ScoringArtifacts:
    """Load the optional scoring model and calibrator from disk.

    A pack registered under its own id accepts artifacts for that id and for
    the built-in domain it extends. The pack's properties are read only when an
    artifact is configured, since a subclass may not have set them up yet.

    Imports the calibration loaders lazily so packs stay importable without
    the calibration extra installed; a None path yields a None field.
    """
    if not (model_path or calibrator_path):
        return ScoringArtifacts()
    domain = pack.pack_id
    schema_version = pack.feature_extractor.schema_version
    accepted_domains = {domain, builtin_domain}

    model: ScoringModel | None = None
    if model_path:
        from resolvekit.calibration.scoring_model import load_scoring_model
        from resolvekit.calibration.vectorize import feature_names_for_domain

        model = load_scoring_model(model_path)
        if model.domain not in accepted_domains:
            raise ValueError(
                f"Scoring model domain {model.domain!r} does not match pack {domain!r}"
            )
        # Saved org models can carry the default geo schema version. Accept them.
        legacy_org = (
            model.domain == "org"
            and model.schema_version == "geo.features.v1"
            and schema_version == "org.features.v1"
        )
        if model.schema_version != schema_version and not legacy_org:
            raise ValueError(
                f"Scoring model schema {model.schema_version!r} does not match "
                f"the feature extractor schema {schema_version!r}"
            )
        # Feature names are known only for the built-in schemas. A subclass with
        # its own extractor defines its own features.
        family = schema_version.removesuffix(".features.v1")
        if family in ("geo", "org"):
            unknown = set(model.feature_names).difference(
                feature_names_for_domain(family)
            )
            if unknown:
                raise ValueError(
                    f"Unknown scoring model features for {domain!r}: {sorted(unknown)}"
                )

    calibrator: Calibrator | None = None
    if calibrator_path:
        from resolvekit.calibration.models import load_calibrator

        calibrator = load_calibrator(calibrator_path)
        if calibrator.domain not in accepted_domains:
            raise ValueError(
                f"Calibrator domain {calibrator.domain!r} does not match pack {domain!r}"
            )

    return ScoringArtifacts(model=model, calibrator=calibrator)
