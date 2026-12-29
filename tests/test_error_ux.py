"""Tests for Polars-style error messages with .hint + add_note (PEP 678)."""

from __future__ import annotations

import traceback

import pytest

from resolvekit.core.errors import (
    AmbiguousResolutionError,
    UnknownCodeSystemError,
    UnknownDomainError,
    UnknownOutputError,
)
from resolvekit.core.errors_base import ExplainNotAvailableError, ResolverError


def test_resolver_error_hint_attribute_set() -> None:
    err = ResolverError("something went wrong", hint="next call")
    assert err.hint == "next call"


def test_resolver_error_add_note_called() -> None:
    """PEP 678 add_note makes the hint appear in formatted tracebacks."""
    err = ResolverError("something went wrong", hint="try X")
    formatted = "".join(traceback.format_exception(type(err), err, None))
    assert "Hint: try X" in formatted


def test_resolver_error_no_hint_no_note() -> None:
    err = ResolverError("something went wrong")
    assert err.hint is None
    assert not getattr(err, "__notes__", [])


def test_unknown_domain_error_format() -> None:
    """Message is uncapitalized with no trailing period, and the suggestion is in .hint."""
    err = UnknownDomainError(unknown=["geo"], available=["geo", "org"])
    msg = str(err)
    assert msg[0].islower(), f"message should start lowercase, got: {msg!r}"
    assert not msg.endswith("."), f"message should not end with period, got: {msg!r}"
    assert err.hint is not None
    assert "available" in err.hint


def test_unknown_domain_error_close_match_in_hint() -> None:
    """Fuzzy close match surfaces in .hint, not in the main message."""
    err = UnknownDomainError(unknown=["gio"], available=["geo", "org"])
    assert err.hint is not None
    assert "geo" in err.hint


@pytest.mark.parametrize("error_type", [UnknownCodeSystemError, UnknownOutputError])
@pytest.mark.parametrize(
    ("name", "suggested"),
    [
        ("iso_3", ["iso3", "iso2"]),
        ("ISO3", ["iso3", "iso2"]),
        ("wbregion", ["WBREGION"]),
    ],
)
def test_unknown_name_hint_suggests_close_matches(
    error_type: type[UnknownCodeSystemError | UnknownOutputError],
    name: str,
    suggested: list[str],
) -> None:
    """The closest names come first in .hint, whatever their letter case."""
    err = error_type(name, available=["iso3", "iso2", "flag", "WBREGION"])
    assert err.hint is not None
    assert err.hint.startswith(f"did you mean: {suggested}")


def test_unknown_code_system_error_message_style() -> None:
    """Message is uncapitalized and has no trailing period."""
    err = UnknownCodeSystemError("xyz", available=["iso3"])
    msg = str(err)
    assert msg[0].islower(), f"message should start lowercase, got: {msg!r}"
    assert not msg.endswith("."), f"message should not end with period, got: {msg!r}"


def test_ambiguous_resolution_error_inherits_and_has_hint() -> None:
    """AmbiguousResolutionError has a useful default hint.

    With no candidate types an entity_types filter cannot help, so the hint
    points to the candidates and on_ambiguous='best'.
    """
    err = AmbiguousResolutionError(candidates=None)
    assert err.hint is not None
    assert ".candidates" in err.hint
    assert "entity_types=" not in err.hint


def test_explain_not_available_error_default_hint() -> None:
    err = ExplainNotAvailableError()
    assert err.hint is not None
    assert "resolver" in err.hint


def test_explain_not_available_error_custom_hint() -> None:
    err = ExplainNotAvailableError(hint="use resolver.resolve(...).explain()")
    assert err.hint == "use resolver.resolve(...).explain()"
