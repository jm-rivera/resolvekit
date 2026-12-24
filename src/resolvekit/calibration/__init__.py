"""Calibration pipeline for ResolveKit scorers.

Provides:
- PlattCalibrator and IsotonicCalibrator models
- Fitting routines (fit_platt, fit_isotonic)
- Evaluation metrics (brier_score, expected_calibration_error, evaluate_calibration)
- load_calibrator / save_calibrator helpers
- Dataset models and labeling utilities
- LogisticScoringModel and related helpers
- train_model / ModelTrainResult for end-to-end ML model training

Every name is imported on first use. Loading a calibrator from JSON at runtime
requires only the core dependencies.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from resolvekit._lazy import lazy_exports

if TYPE_CHECKING:
    from resolvekit.calibration.dataset import (
        CalibrationDataset,
        LabeledExample,
        label_examples,
        load_examples_jsonl,
        save_examples_jsonl,
    )
    from resolvekit.calibration.evaluation import (
        CalibrationBin,
        CalibrationMetrics,
        brier_score,
        calibration_curve_data,
        evaluate_calibration,
        expected_calibration_error,
    )
    from resolvekit.calibration.models import (
        Calibrator,
        IsotonicCalibrator,
        PlattCalibrator,
        StratifiedCalibrator,
        load_calibrator,
        save_calibrator,
    )
    from resolvekit.calibration.scoring_model import (
        LogisticScoringModel,
        load_scoring_model,
        save_scoring_model,
    )
    from resolvekit.calibration.train import (
        ModelTrainResult,
        TrainResult,
        run_adapters,
        train_calibrator,
        train_model,
    )
else:
    # Loading a calibrator needs one of these modules. ``train`` needs NumPy, pandas
    # and scikit-learn, which are not runtime dependencies.
    __getattr__, __dir__ = lazy_exports(
        __name__,
        {
            "resolvekit.calibration.dataset": [
                "CalibrationDataset",
                "LabeledExample",
                "label_examples",
                "load_examples_jsonl",
                "save_examples_jsonl",
            ],
            "resolvekit.calibration.evaluation": [
                "CalibrationBin",
                "CalibrationMetrics",
                "brier_score",
                "calibration_curve_data",
                "evaluate_calibration",
                "expected_calibration_error",
            ],
            "resolvekit.calibration.models": [
                "Calibrator",
                "IsotonicCalibrator",
                "PlattCalibrator",
                "StratifiedCalibrator",
                "load_calibrator",
                "save_calibrator",
            ],
            "resolvekit.calibration.scoring_model": [
                "LogisticScoringModel",
                "load_scoring_model",
                "save_scoring_model",
            ],
            "resolvekit.calibration.train": [
                "ModelTrainResult",
                "TrainResult",
                "run_adapters",
                "train_calibrator",
                "train_model",
            ],
        },
        submodules=["dataset", "evaluation", "models", "scoring_model", "vectorize"],
    )

__all__ = [
    "CalibrationBin",
    "CalibrationDataset",
    "CalibrationMetrics",
    "Calibrator",
    "IsotonicCalibrator",
    "LabeledExample",
    "LogisticScoringModel",
    "ModelTrainResult",
    "PlattCalibrator",
    "StratifiedCalibrator",
    "TrainResult",
    "brier_score",
    "calibration_curve_data",
    "evaluate_calibration",
    "expected_calibration_error",
    "label_examples",
    "load_calibrator",
    "load_examples_jsonl",
    "load_scoring_model",
    "run_adapters",
    "save_calibrator",
    "save_examples_jsonl",
    "save_scoring_model",
    "train_calibrator",
    "train_model",
]
