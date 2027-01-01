"""Platt and isotonic fitting with scikit-learn, an optional dependency.

Install it with ``pip install resolvekit[calibration]``. The fitted parameters
go into Pydantic models, which predict without scikit-learn.
"""

from __future__ import annotations

import math

from resolvekit.calibration.models import (
    IsotonicCalibrator,
    PlattCalibrator,
)

_SKLEARN_INSTALL_MSG = (
    "scikit-learn is required for calibration fitting. "
    "Install with: pip install resolvekit[calibration]"
)


def _validate_inputs(
    scores: list[float], labels: list[int], min_examples: int = 2
) -> tuple[list[float], list[int]]:
    """Validate and filter calibration inputs."""
    if len(scores) < min_examples:
        raise ValueError(f"Need at least {min_examples} examples, got {len(scores)}")
    if len(scores) != len(labels):
        raise ValueError(
            f"scores and labels must have the same length: "
            f"{len(scores)} != {len(labels)}"
        )

    clean_scores = []
    clean_labels = []
    for s, lbl in zip(scores, labels, strict=False):
        if math.isfinite(s):
            clean_scores.append(s)
            clean_labels.append(lbl)

    if len(clean_scores) < min_examples:
        raise ValueError(
            f"After filtering NaN/inf, need at least {min_examples} examples, "
            f"got {len(clean_scores)}"
        )

    if len(set(clean_labels)) < 2:
        raise ValueError("Need both positive and negative examples for calibration")

    return clean_scores, clean_labels


def fit_platt(scores: list[float], labels: list[int], domain: str) -> PlattCalibrator:
    """Fit Platt scaling (sigmoid calibration) using sklearn.

    Uses LogisticRegression on (raw_score, label) pairs to fit the
    sigmoid P(correct) = 1 / (1 + exp(A*s + B)). The fitted
    coefficients are extracted into a PlattCalibrator for lightweight
    JSON-serializable prediction.

    Requires scikit-learn: pip install resolvekit[calibration]
    """
    try:
        import numpy as np
        from sklearn.linear_model import LogisticRegression
    except ImportError:
        raise ImportError(_SKLEARN_INSTALL_MSG) from None

    scores, labels = _validate_inputs(scores, labels)

    X = np.array(scores).reshape(-1, 1)  # noqa: N806 (sklearn convention)
    y = np.array(labels)

    # A high C means almost no regularization.
    lr = LogisticRegression(C=1e10, solver="lbfgs", max_iter=1000)
    lr.fit(X, y)

    # sklearn's LogisticRegression gives P(y=1) = 1 / (1 + exp(-(w*x + b)))
    # Our PlattCalibrator uses P(y=1) = 1 / (1 + exp(A*x + B))
    # So A = -w, B = -b
    w = float(lr.coef_[0][0])
    b = float(lr.intercept_[0])

    return PlattCalibrator(a=-w, b=-b, domain=domain, fit_n_samples=len(scores))


def fit_isotonic(
    scores: list[float], labels: list[int], domain: str
) -> IsotonicCalibrator:
    """Fit isotonic regression using sklearn.

    Uses sklearn's IsotonicRegression (PAVA algorithm) and extracts
    the fitted breakpoints into an IsotonicCalibrator for lightweight
    JSON-serializable prediction.

    Requires scikit-learn: pip install resolvekit[calibration]
    """
    try:
        from sklearn.isotonic import IsotonicRegression
    except ImportError:
        raise ImportError(_SKLEARN_INSTALL_MSG) from None

    scores, labels = _validate_inputs(scores, labels)

    ir = IsotonicRegression(out_of_bounds="clip", increasing=True)
    ir.fit(scores, labels)

    xs = [float(x) for x in ir.X_thresholds_]
    ys = [float(y) for y in ir.y_thresholds_]

    return IsotonicCalibrator(xs=xs, ys=ys, domain=domain, fit_n_samples=len(scores))
