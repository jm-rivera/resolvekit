"""Wire format of BuildReport and LastError.

``build_report.json`` carries an ``error`` string, ``state.sqlite`` does not, and
stored rows that have one still load.
"""

from __future__ import annotations

from resolvekit.builder.pipeline.types import LastError


def test_build_report_payload_contains_legacy_error_field() -> None:
    """The build_report.json payload keeps ``last_error.error``."""
    err = LastError(stage="discover", error_type="RuntimeError", message="boom")
    payload = err.dump_for_build_report()
    assert payload["error"] == "RuntimeError: boom"
    assert payload["stage"] == "discover"
    assert payload["error_type"] == "RuntimeError"
    assert payload["message"] == "boom"
    assert payload["timestamp"]


def test_last_error_default_dump_excludes_legacy_error_field() -> None:
    """model_dump, used for state.sqlite, omits ``error``.

    Making the property a @computed_field would add it back.
    """
    err = LastError(stage="discover", error_type="RuntimeError", message="boom")
    payload = err.model_dump(mode="json")
    assert "error" not in payload
    assert set(payload) == {"stage", "error_type", "message", "timestamp"}


def test_last_error_loads_legacy_state_with_error_field() -> None:
    """A state.sqlite row with an ``error`` key loads, because extra='ignore'."""
    legacy_payload = {
        "stage": "discover",
        "error_type": "RuntimeError",
        "message": "boom",
        "error": "RuntimeError: boom",
        "timestamp": "2026-01-01T00:00:00+00:00",
    }
    err = LastError.model_validate(legacy_payload)
    assert err.stage == "discover"
    assert err.error_type == "RuntimeError"
    assert err.message == "boom"
    assert err.timestamp == "2026-01-01T00:00:00+00:00"
    assert err.error == "RuntimeError: boom"
