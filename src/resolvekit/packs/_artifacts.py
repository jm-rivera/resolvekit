"""Scoring artifact loader shared by all packs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from resolvekit.calibration.models import Calibrator
    from resolvekit.core.engine.interfaces import ScoringModel


@dataclass(frozen=True)
class ScoringArtifacts:
    """A pack's optional scoring model + calibrator, either may be None."""

    model: ScoringModel | None = None
    calibrator: Calibrator | None = None


def load_scoring_artifacts(
    *,
    model_path: str | None,
    calibrator_path: str | None,
    domain: str,
    schema_version: str,
) -> ScoringArtifacts:
    """Load the optional scoring model and calibrator from disk.

    Imports the calibration loaders lazily so packs stay importable without
    the calibration extra installed; a None path yields a None field.
    """
    # A pack registered under its own id can reuse artifacts fitted for the
    # built-in feature schema it extracts.
    family = schema_version.removesuffix(".features.v1")
    accepted_domains = {domain, family}

    model: ScoringModel | None = None
    if model_path:
        from resolvekit.calibration.scoring_model import load_scoring_model
        from resolvekit.calibration.vectorize import feature_names_for_domain

        model = load_scoring_model(model_path)
        if model.domain not in accepted_domains:
            raise ValueError(
                f"Scoring model domain {model.domain!r} does not match pack {domain!r}"
            )
        # fit_scoring_model used to save org models with the geo default.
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
