"""Tests for text normalization utilities."""

import pytest

from resolvekit.core.util.normalization import (
    fold_for_match,
    fold_to_ascii,
    without_accents,
)


@pytest.mark.parametrize(
    ("text", "folded"),
    [
        ("São Tomé", "sao tome"),
        ("Se\u0301ne\u0301gal", "senegal"),
        ("Đắk Đoa", "dak doa"),
        ("Tromsø", "tromso"),
        ("Łódź", "lodz"),
        ("K\N{LATIN SMALL LETTER DOTLESS I}rkağaç", "kirkagac"),
        ("İzmir", "izmir"),
        ("Gießen", "giessen"),
        ("Zürich", "zurich"),
        ("Côte d\N{RIGHT SINGLE QUOTATION MARK}Ivoire", "cote d'ivoire"),
        ("Côte d\N{MODIFIER LETTER APOSTROPHE}Ivoire", "cote d'ivoire"),
        ("Côte d`Ivoire", "cote d'ivoire"),
        ("Guinée\N{EN DASH}Bissau", "guinee-bissau"),
        ("Guinée\N{NON-BREAKING HYPHEN}Bissau", "guinee-bissau"),
        ("Ελλάδα", None),
        ("Hawai\N{MODIFIER LETTER TURNED COMMA}i", None),
    ],
)
def test_fold_to_ascii(text: str, folded: str | None) -> None:
    assert fold_to_ascii(text) == folded


class TestTextNormalizer:
    """Tests for core text normalization."""

    def test_unicode_normalization(self):
        from resolvekit.core.util.normalization import TextNormalizer

        normalizer = TextNormalizer()

        # NFC normalization (composed form)
        assert normalizer.normalize("cafe\u0301") == "café"  # Should be NFC

    def test_casefolding(self):
        from resolvekit.core.util.normalization import TextNormalizer

        normalizer = TextNormalizer()

        result = normalizer.normalize("United States")
        assert result == "united states"

    def test_whitespace_normalization(self):
        from resolvekit.core.util.normalization import TextNormalizer

        normalizer = TextNormalizer()

        result = normalizer.normalize("  United   States  ")
        assert result == "united states"

    def test_preserves_original(self):
        from resolvekit.core.util.normalization import TextNormalizer

        normalizer = TextNormalizer()

        text = "United States"
        result = normalizer.normalize_with_original(text)

        assert result.original == "United States"
        assert result.normalized == "united states"


class TestNormalizationProfile:
    """Tests for normalization profiles."""

    def test_default_profile(self):
        from resolvekit.core.util.normalization import NormalizationProfile

        profile = NormalizationProfile()
        assert profile.casefold is True
        assert profile.unicode_nfc is True

    def test_custom_profile(self):
        from resolvekit.core.util.normalization import NormalizationProfile

        profile = NormalizationProfile(
            casefold=False,
            strip_punctuation=True,
        )
        assert profile.casefold is False
        assert profile.strip_punctuation is True


def test_folds_of_ascii_text_lower_case_it_and_straighten_the_grave_accent():
    text = "Cote d`IVOIRE, St. John's (2)"
    assert fold_for_match(text) == "cote d`ivoire, st. john's (2)"
    assert without_accents(text) == "cote d'ivoire, st. john's (2)"
