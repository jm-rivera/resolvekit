"""Tests for model package exports."""


def test_model_exports():
    from resolvekit.core.model import (
        ResolutionStatus,
        Severity,
    )

    assert ResolutionStatus.RESOLVED == "resolved"
    assert Severity.HARD == "hard"
