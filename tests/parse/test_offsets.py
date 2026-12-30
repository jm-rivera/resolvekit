"""Tests for normalize_aligned(), the offset-tracking normalizer.

``normalize_aligned(raw, profile)`` returns ``(normalized, starts, ends)``, where
both lists have length ``len(normalized)``:

- ``starts[i]`` is the first raw index for normalized char i.
- ``ends[i]`` is one past the last raw index consumed by normalized char i.

``raw[starts[ns]:ends[ne-1]]`` recovers the exact raw surface for normalized
span ``[ns, ne)``. Re-normalizing that surface returns ``normalized[ns:ne]``,
except when the span ends inside a casefold expansion.
"""

from __future__ import annotations

import pytest

from resolvekit._core.parse.offsets import normalize_aligned
from resolvekit._core.util.normalization import NormalizationProfile
from resolvekit._packs.geo.pack import GEO_NORMALIZATION_PROFILE
from resolvekit._packs.org.pack import ORG_NORMALIZATION_PROFILE


def assert_invariants(
    raw: str,
    normalized: str,
    starts: list[int],
    ends: list[int],
    *,
    spans: list[tuple[int, int, str]],
    profile: NormalizationProfile,
) -> None:
    """Assert structural invariants and exact-surface round-trip for *spans*.

    Args:
        raw: Original input string.
        normalized: Normalized output from normalize_aligned.
        starts: Raw-start map from normalize_aligned.
        ends: Raw-end map from normalize_aligned.
        spans: List of ``(ns, ne, expected_raw_surface)`` triples to check.
        profile: The profile used to produce the outputs.
    """
    assert len(starts) == len(normalized), (
        f"len(starts)={len(starts)} != len(normalized)={len(normalized)}"
    )
    assert len(ends) == len(normalized), (
        f"len(ends)={len(ends)} != len(normalized)={len(normalized)}"
    )
    for i in range(len(normalized)):
        assert ends[i] >= starts[i], f"ends[{i}]={ends[i]} < starts[{i}]={starts[i]}"
    for i in range(1, len(normalized)):
        assert starts[i] >= starts[i - 1], (
            f"starts not non-decreasing at {i}: {starts[i - 1]} > {starts[i]}"
        )

    for ns, ne, expected_surface in spans:
        recovered = raw[starts[ns] : ends[ne - 1]]
        assert recovered == expected_surface, (
            f"span [{ns},{ne}) recovered {recovered!r}, expected {expected_surface!r}"
        )
        re_norm, _, _ = normalize_aligned(recovered, profile)
        assert re_norm == normalized[ns:ne], (
            f"round-trip failed for span [{ns},{ne}): "
            f"re_norm={re_norm!r}, expected={normalized[ns:ne]!r}"
        )


PROFILES = [
    pytest.param(GEO_NORMALIZATION_PROFILE, id="geo"),
    pytest.param(ORG_NORMALIZATION_PROFILE, id="org"),
]


@pytest.mark.parametrize("profile", PROFILES)
def test_ascii_identity(profile: NormalizationProfile) -> None:
    raw = "Kenya"
    normalized, starts, ends = normalize_aligned(raw, profile)
    assert normalized == "kenya"
    assert starts == [0, 1, 2, 3, 4]
    assert ends == [1, 2, 3, 4, 5]
    assert_invariants(
        raw, normalized, starts, ends, spans=[(0, 5, "Kenya")], profile=profile
    )


@pytest.mark.parametrize("profile", PROFILES)
def test_strasse_casefold_expansion(profile: NormalizationProfile) -> None:
    raw = "Straße"  # 6 raw chars, and ß casefolds to ss
    normalized, starts, ends = normalize_aligned(raw, profile)
    assert normalized == "strasse"  # 7 chars
    assert len(starts) == len(ends) == 7

    # Both 's' chars from ß share ß's raw position (4) and raw-end (5).
    ss_start = normalized.index("ss")
    assert starts[ss_start] == 4
    assert starts[ss_start + 1] == 4
    assert ends[ss_start] == 5
    assert ends[ss_start + 1] == 5

    assert_invariants(
        raw, normalized, starts, ends, spans=[(0, 7, "Straße")], profile=profile
    )


def test_html_entity_geo_profile() -> None:
    raw = "&amp;Spain"
    normalized, starts, ends = normalize_aligned(raw, GEO_NORMALIZATION_PROFILE)
    # &amp; (5 raw chars) decodes to one &, and "Spain" casefolds to "spain"
    assert normalized == "&spain"
    assert len(starts) == len(ends) == 6

    # The '&' output char spans the whole entity token in raw.
    assert starts[0] == 0
    assert ends[0] == 5  # one-past ';' of '&amp;'

    assert_invariants(
        raw,
        normalized,
        starts,
        ends,
        spans=[(1, 6, "Spain")],
        profile=GEO_NORMALIZATION_PROFILE,
    )


def test_html_entity_org_profile_passthrough() -> None:
    # The org profile does not decode HTML entities. It strips "&" and ";" as
    # punctuation, so the result is "ampspain".
    raw = "&amp;Spain"
    normalized, starts, ends = normalize_aligned(raw, ORG_NORMALIZATION_PROFILE)
    assert "spain" in normalized
    assert len(starts) == len(ends) == len(normalized)


def test_markdown_strip_standalone_exact_surface() -> None:
    raw = "**Italy**"
    normalized, starts, ends = normalize_aligned(raw, GEO_NORMALIZATION_PROFILE)
    assert normalized == "italy"
    assert len(starts) == len(ends) == 5

    assert raw[starts[0] : ends[4]] == "Italy", (
        f"Expected 'Italy', got {raw[starts[0] : ends[4]]!r}"
    )

    assert_invariants(
        raw,
        normalized,
        starts,
        ends,
        spans=[(0, 5, "Italy")],
        profile=GEO_NORMALIZATION_PROFILE,
    )


def test_markdown_strip_embedded_exact_surface() -> None:
    raw = "**Kenya** Somalia"
    normalized, starts, ends = normalize_aligned(raw, GEO_NORMALIZATION_PROFILE)
    assert "kenya" in normalized
    assert "somalia" in normalized

    kenya_ns = normalized.index("kenya")
    kenya_ne = kenya_ns + 5
    somalia_ns = normalized.index("somalia")
    somalia_ne = somalia_ns + 7

    assert raw[starts[kenya_ns] : ends[kenya_ne - 1]] == "Kenya", (
        f"Expected 'Kenya', got {raw[starts[kenya_ns] : ends[kenya_ne - 1]]!r}"
    )
    assert raw[starts[somalia_ns] : ends[somalia_ne - 1]] == "Somalia"

    assert_invariants(
        raw,
        normalized,
        starts,
        ends,
        spans=[(kenya_ns, kenya_ne, "Kenya"), (somalia_ns, somalia_ne, "Somalia")],
        profile=GEO_NORMALIZATION_PROFILE,
    )


def test_markdown_strip_embedded_start_precision() -> None:
    """The start offset of Italy points at 'I' in raw."""
    raw = "Report on **Italy** today"
    normalized, starts, ends = normalize_aligned(raw, GEO_NORMALIZATION_PROFILE)
    italy_ns = normalized.index("italy")
    italy_ne = italy_ns + 5

    assert raw[starts[italy_ns]] == "I"
    assert raw[starts[italy_ns] : ends[italy_ne - 1]] == "Italy"

    assert_invariants(
        raw,
        normalized,
        starts,
        ends,
        spans=[(italy_ns, italy_ne, "Italy")],
        profile=GEO_NORMALIZATION_PROFILE,
    )


@pytest.mark.parametrize("profile", PROFILES)
def test_nfc_combining_accent(profile: NormalizationProfile) -> None:
    # Pre-composed: NFC fast-path (length unchanged).
    raw = "Café"
    normalized, starts, ends = normalize_aligned(raw, profile)
    assert normalized == "café"
    assert len(starts) == len(ends) == 4
    assert_invariants(
        raw, normalized, starts, ends, spans=[(0, 4, raw)], profile=profile
    )


@pytest.mark.parametrize("profile", PROFILES)
def test_whitespace_collapse(profile: NormalizationProfile) -> None:
    raw = "New   York"
    normalized, starts, ends = normalize_aligned(raw, profile)
    assert normalized == "new york"
    assert len(starts) == len(ends) == 8

    york_ns = normalized.index("york")
    york_ne = york_ns + 4
    assert_invariants(
        raw,
        normalized,
        starts,
        ends,
        spans=[(york_ns, york_ne, "York")],
        profile=profile,
    )


@pytest.mark.parametrize("profile", PROFILES)
def test_leading_whitespace_strip(profile: NormalizationProfile) -> None:
    raw = "  Kenya"
    normalized, starts, ends = normalize_aligned(raw, profile)
    assert normalized == "kenya"
    assert len(starts) == 5

    # 'k' maps to raw 'K' at index 2.
    assert starts[0] == 2
    assert_invariants(
        raw, normalized, starts, ends, spans=[(0, 5, "Kenya")], profile=profile
    )


def test_mixed_markdown_entity_geo() -> None:
    raw = "drought in **Kenya** &amp; Somalia"
    normalized, starts, ends = normalize_aligned(raw, GEO_NORMALIZATION_PROFILE)
    # After all transforms: "drought in kenya & somalia"
    assert "kenya" in normalized
    assert "somalia" in normalized
    assert len(starts) == len(ends) == len(normalized)

    kenya_ns = normalized.index("kenya")
    kenya_ne = kenya_ns + 5
    somalia_ns = normalized.index("somalia")
    somalia_ne = somalia_ns + 7

    assert raw[starts[kenya_ns] : ends[kenya_ne - 1]] == "Kenya"
    assert raw[starts[somalia_ns] : ends[somalia_ne - 1]] == "Somalia"

    assert_invariants(
        raw,
        normalized,
        starts,
        ends,
        spans=[
            (kenya_ns, kenya_ne, "Kenya"),
            (somalia_ns, somalia_ne, "Somalia"),
        ],
        profile=GEO_NORMALIZATION_PROFILE,
    )


def test_strip_diacritics_raises() -> None:
    profile = NormalizationProfile(strip_diacritics=True)
    with pytest.raises(ValueError, match="strip_diacritics"):
        normalize_aligned("Espana", profile)


@pytest.mark.parametrize("profile", PROFILES)
def test_empty_string(profile: NormalizationProfile) -> None:
    normalized, starts, ends = normalize_aligned("", profile)
    assert normalized == ""
    assert starts == []
    assert ends == []


def test_org_punctuation_strip() -> None:
    # The org profile strips & as punctuation
    raw = "AT&T"
    normalized, starts, ends = normalize_aligned(raw, ORG_NORMALIZATION_PROFILE)
    assert normalized == "att"
    assert len(starts) == len(ends) == 3

    # The output chars come from raw indices 0, 1 and 3
    assert starts[0] == 0
    assert starts[1] == 1
    assert starts[2] == 3

    assert_invariants(
        raw,
        normalized,
        starts,
        ends,
        spans=[(0, 3, "AT&T")],
        profile=ORG_NORMALIZATION_PROFILE,
    )


@pytest.mark.parametrize("profile", PROFILES)
def test_casefold_expansion_raw_surface_always_clean(
    profile: NormalizationProfile,
) -> None:
    """The recovered surface keeps ß whole when a span ends inside its expansion.

    'Weiß' normalizes to 'weiss' with starts=[0,1,2,3,3] and ends=[1,2,3,4,4].
    Span [0,4) ('weis') ends between the two chars from ß. It recovers 'Weiß',
    which re-normalizes to 'weiss', so the round-trip does not hold.
    """
    raw = "Weiß"
    normalized, starts, ends = normalize_aligned(raw, profile)
    assert normalized == "weiss", f"Expected 'weiss', got {normalized!r}"
    assert len(starts) == len(ends) == 5

    # Both 's' chars from ß share the same raw position (index 3, ends=4).
    assert starts[3] == 3
    assert starts[4] == 3
    assert ends[3] == 4
    assert ends[4] == 4

    # Span [0,4) is 'weis'. It recovers the whole raw surface.
    ns, ne = 0, 4
    raw_surface = raw[starts[ns] : ends[ne - 1]]
    assert raw_surface == "Weiß", (
        f"Surface recovery must not split ß: got {raw_surface!r}"
    )

    # Documented exception: round-trip does not hold for mid-expansion spans.
    renorm = normalize_aligned(raw_surface, profile)[0]
    assert renorm == "weiss"  # re-normalizes the full ß to ss
    assert normalized[ns:ne] == "weis"  # matched pattern was only 4 chars
    assert renorm != normalized[ns:ne], (
        "Round-trip invariant should NOT hold for mid-casefold-expansion span — "
        "if this assertion fails the invariant is now fixed, update this test."
    )


@pytest.mark.parametrize("profile", PROFILES)
def test_casefold_expansion_whole_token_round_trips(
    profile: NormalizationProfile,
) -> None:
    raw = "Weiß"
    normalized, starts, ends = normalize_aligned(raw, profile)
    assert normalized == "weiss"

    ns, ne = 0, 5
    raw_surface = raw[starts[ns] : ends[ne - 1]]
    assert raw_surface == "Weiß"
    renorm = normalize_aligned(raw_surface, profile)[0]
    assert renorm == normalized[ns:ne], (
        f"Whole-token round-trip failed: {renorm!r} != {normalized[ns:ne]!r}"
    )
