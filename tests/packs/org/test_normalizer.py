"""Tests for OrgNormalizer."""

from resolvekit._core.linking import Normalizer


class TestOrgNormalizer:
    def test_satisfies_normalizer_protocol(self):
        from resolvekit._packs.org.normalizer import OrgNormalizer

        normalizer = OrgNormalizer()
        assert isinstance(normalizer, Normalizer)

    def test_normalize_name_lowercases(self):
        from resolvekit._packs.org.normalizer import OrgNormalizer

        normalizer = OrgNormalizer()
        assert normalizer.normalize_name("APPLE") == "apple"
        assert normalizer.normalize_name("Microsoft") == "microsoft"

    def test_normalize_name_strips_legal_suffixes(self):
        from resolvekit._packs.org.normalizer import OrgNormalizer

        normalizer = OrgNormalizer()
        assert normalizer.normalize_name("Apple Inc.") == "apple"
        assert normalizer.normalize_name("Microsoft Corporation") == "microsoft"
        assert normalizer.normalize_name("Amazon.com, Inc.") == "amazon.com"
        assert normalizer.normalize_name("Siemens AG") == "siemens"
        assert normalizer.normalize_name("BMW GmbH") == "bmw"
        assert normalizer.normalize_name("LVMH SA") == "lvmh"
        assert normalizer.normalize_name("Danone S.A.S.") == "danone"
        assert normalizer.normalize_name("Canon Co., Ltd.") == "canon"
        assert normalizer.normalize_name("Deere & Company") == "deere"
        assert normalizer.normalize_name("CRH Public Limited Company") == "crh"
        assert normalizer.normalize_name("SAS") == "sas"
        assert normalizer.normalize_name("The Company") == "the company"
        assert normalizer.normalize_name("Toyota Ltd") == "toyota"
        assert normalizer.normalize_name("Samsung LLC") == "samsung"

    def test_normalize_name_collapses_whitespace(self):
        from resolvekit._packs.org.normalizer import OrgNormalizer

        normalizer = OrgNormalizer()
        assert normalizer.normalize_name("General   Electric") == "general electric"
        assert normalizer.normalize_name("  Tesla  ") == "tesla"

    def test_normalize_name_applies_nfkc(self):
        from resolvekit._packs.org.normalizer import OrgNormalizer

        normalizer = OrgNormalizer()
        assert normalizer.normalize_name("ﬁdelity") == "fidelity"

    def test_normalize_code_lei_casefolds(self):
        """The builder stores codes in lowercase."""
        from resolvekit._packs.org.normalizer import OrgNormalizer

        normalizer = OrgNormalizer()
        assert (
            normalizer.normalize_code("lei", "HWUPKR0MPOU8FGXBT394")
            == "hwupkr0mpou8fgxbt394"
        )

    def test_normalize_code_duns_strips_dashes(self):
        from resolvekit._packs.org.normalizer import OrgNormalizer

        normalizer = OrgNormalizer()
        assert normalizer.normalize_code("duns", "06-100-7705") == "061007705"
        assert normalizer.normalize_code("duns", "061007705") == "061007705"

    def test_normalize_code_ticker_casefolds(self):
        """The builder stores codes in lowercase."""
        from resolvekit._packs.org.normalizer import OrgNormalizer

        normalizer = OrgNormalizer()
        assert normalizer.normalize_code("ticker", "AAPL") == "aapl"
        assert normalizer.normalize_code("ticker", "Msft") == "msft"

    def test_normalize_code_dcid_casefolds(self):
        """The builder stores codes in lowercase."""
        from resolvekit._packs.org.normalizer import OrgNormalizer

        normalizer = OrgNormalizer()
        assert normalizer.normalize_code("dcid", "org/Apple") == "org/apple"

    def test_normalize_code_permid_strips_whitespace(self):
        from resolvekit._packs.org.normalizer import OrgNormalizer

        normalizer = OrgNormalizer()
        assert normalizer.normalize_code("permid", " 5037066765 ") == "5037066765"
