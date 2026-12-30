"""Tests for markdown and HTML normalization flags on NormalizationProfile."""

import pytest

from resolvekit._core.util.normalization import NormalizationProfile, TextNormalizer
from resolvekit._packs.geo.pack import GEO_NORMALIZATION_PROFILE


class TestDecodeHtmlEntities:
    def test_off_by_default(self):
        normalizer = TextNormalizer()
        # casefold leaves "&amp;" unchanged.
        assert normalizer.normalize("&amp;A") == "&amp;a"

    def test_enabled_decodes_amp(self):
        profile = NormalizationProfile(decode_html_entities=True)
        normalizer = TextNormalizer(profile)
        assert normalizer.normalize("&amp;A") == "&a"

    def test_enabled_decodes_lt_gt(self):
        profile = NormalizationProfile(decode_html_entities=True)
        normalizer = TextNormalizer(profile)
        assert normalizer.normalize("&lt;tag&gt;") == "<tag>"

    def test_enabled_decodes_numeric_entity(self):
        profile = NormalizationProfile(decode_html_entities=True)
        normalizer = TextNormalizer(profile)
        result = normalizer.normalize("Cote&#39;d Ivoire")
        assert "'" in result

    def test_no_entities_in_input_unchanged(self):
        profile = NormalizationProfile(decode_html_entities=True)
        normalizer = TextNormalizer(profile)
        assert normalizer.normalize("France") == "france"


class TestStripMarkdownFormatting:
    def test_strip_bold_asterisks(self):
        profile = NormalizationProfile(strip_markdown_formatting=True)
        normalizer = TextNormalizer(profile)
        assert normalizer.normalize("**United States**") == "united states"

    def test_strip_italic_underscore(self):
        profile = NormalizationProfile(strip_markdown_formatting=True)
        normalizer = TextNormalizer(profile)
        assert normalizer.normalize("_Italy_") == "italy"

    def test_strip_strikethrough(self):
        profile = NormalizationProfile(strip_markdown_formatting=True)
        normalizer = TextNormalizer(profile)
        assert normalizer.normalize("~~Germany~~") == "germany"

    def test_strip_code_backtick(self):
        profile = NormalizationProfile(strip_markdown_formatting=True)
        normalizer = TextNormalizer(profile)
        assert normalizer.normalize("`France`") == "france"

    def test_strip_leading_hash(self):
        profile = NormalizationProfile(strip_markdown_formatting=True)
        normalizer = TextNormalizer(profile)
        assert normalizer.normalize("# Italy") == "italy"

    def test_strip_leading_at(self):
        profile = NormalizationProfile(strip_markdown_formatting=True)
        normalizer = TextNormalizer(profile)
        assert normalizer.normalize("@Italy") == "italy"

    def test_strip_leading_blockquote(self):
        profile = NormalizationProfile(strip_markdown_formatting=True)
        normalizer = TextNormalizer(profile)
        assert normalizer.normalize("> France") == "france"

    def test_plain_text_unchanged(self):
        profile = NormalizationProfile(strip_markdown_formatting=True)
        normalizer = TextNormalizer(profile)
        assert normalizer.normalize("Germany") == "germany"


class TestGeoProfileFlags:
    def test_geo_profile_enables_strip_markdown(self):
        assert GEO_NORMALIZATION_PROFILE.strip_markdown_formatting is True

    def test_geo_profile_enables_decode_html(self):
        assert GEO_NORMALIZATION_PROFILE.decode_html_entities is True


class TestShortCircuitGuard:
    def test_no_hint_character_skips_md_html_passes(self, monkeypatch):
        import html as html_module

        calls: list[str] = []
        original = html_module.unescape

        def _tracking_unescape(s: str) -> str:
            calls.append(s)
            return original(s)

        profile = NormalizationProfile(
            decode_html_entities=True, strip_markdown_formatting=True
        )
        monkeypatch.setattr(html_module, "unescape", _tracking_unescape)
        normalizer = TextNormalizer(profile)
        normalizer.normalize("foo bar")
        assert not calls, "html.unescape should not be called for plain text"


class TestCacheInvariantAcrossProfiles:
    def test_different_flag_settings_produce_different_results(self):
        input_text = "&amp;Italy"
        plain = TextNormalizer(NormalizationProfile())
        html_on = TextNormalizer(NormalizationProfile(decode_html_entities=True))
        assert plain.normalize(input_text) != html_on.normalize(input_text)

    def test_same_normalizer_instance_caches_correctly(self):
        profile = NormalizationProfile(decode_html_entities=True)
        normalizer = TextNormalizer(profile)
        result1 = normalizer.normalize("&amp;A")
        result2 = normalizer.normalize("&amp;A")
        assert result1 == result2 == "&a"


class TestCombinedFlags:
    def test_html_then_markdown(self):
        """HTML entity decode runs before markdown strip."""
        profile = NormalizationProfile(
            decode_html_entities=True, strip_markdown_formatting=True
        )
        normalizer = TextNormalizer(profile)
        # &amp; decodes to &, which the markdown pass leaves alone.
        result = normalizer.normalize("**&amp;Italy**")
        assert result == "&italy"

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("**France**", "france"),
            ("_Germany_", "germany"),
            ("# Italy", "italy"),
            ("&amp;Spain", "&spain"),
            ("> Brazil", "brazil"),
            ("`Japan`", "japan"),
        ],
    )
    def test_geo_normalizer_strips_common_patterns(self, raw: str, expected: str):
        normalizer = TextNormalizer(GEO_NORMALIZATION_PROFILE)
        assert normalizer.normalize(raw) == expected
