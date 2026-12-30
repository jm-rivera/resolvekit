"""Gate predicates pass dotted initialisms and block missing-value markers."""

from __future__ import annotations

import pytest

from resolvekit._packs.geo.sources._short_input import (
    is_dotted_initialism,
    is_punctuation_noise,
)
from resolvekit._shared.sources.short_input import is_degenerate_token

# Dotted letter initialisms must pass the punctuation-noise gate.
_DOTTED_INITIALISMS = ["u.s.a.", "u.s.a", "u.k.", "d.c.", "e.u.", "n.z."]

# Missing-value markers and punctuation noise must stay blocked.
_NULL_MARKERS = ["#n/a", "n/a", "--", "---", ".", "?", "-", ""]


@pytest.mark.parametrize("text", _DOTTED_INITIALISMS)
def test_dotted_initialism_recognized(text: str) -> None:
    assert is_dotted_initialism(text) is True


@pytest.mark.parametrize("text", _NULL_MARKERS)
def test_null_marker_not_a_dotted_initialism(text: str) -> None:
    assert is_dotted_initialism(text) is False


@pytest.mark.parametrize("text", _DOTTED_INITIALISMS)
def test_dotted_initialism_passes_punctuation_gate(text: str) -> None:
    assert is_punctuation_noise(text) is False


@pytest.mark.parametrize("text", _NULL_MARKERS)
def test_null_marker_stays_blocked_by_punctuation_gate(text: str) -> None:
    assert is_punctuation_noise(text) is True


@pytest.mark.parametrize("text", ["n.a.", "n.a", "N.A.", "N.A"])
def test_dotted_na_still_caught_by_degenerate_token(text: str) -> None:
    """'N.A.' reads as a dotted initialism and is also a null marker.

    ``short_input_blocked`` runs ``is_degenerate_token`` before the punctuation
    gate, so it is blocked.
    """
    assert is_degenerate_token(text) is True


@pytest.mark.parametrize("text", ["usa.", ".usa", "u.sa", "a.b.cd"])
def test_non_initialism_dotted_shapes_not_treated_as_initialism(text: str) -> None:
    """Multi-letter runs around periods are not single-letter initialisms."""
    assert is_dotted_initialism(text) is False


@pytest.mark.parametrize("mark", "#/\\-_.,;:!?*|()[]{}'\"`")
def test_every_listed_mark_is_stripped_before_the_length_check(mark: str) -> None:
    assert is_punctuation_noise(mark * 2) is True
    assert is_punctuation_noise(f" n{mark}{mark}ab ") is True
    assert is_punctuation_noise(f"n{mark}abcd") is False
