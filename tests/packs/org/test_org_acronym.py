"""Tests for OrgAcronymSource."""

from __future__ import annotations

from typing import ClassVar


class TestOrgAcronymSource:
    def test_source_properties(self):
        from resolvekit._packs.org.sources.acronym import OrgAcronymSource

        source = OrgAcronymSource()
        assert source.name == "org_acronym"

    def test_finds_eu_acronym(self):
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.org.sources.acronym import OrgAcronymSource

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                if value_norm == "eu" and name_kinds and "acronym" in name_kinds:
                    return ["org/EU"]
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        source = OrgAcronymSource()
        query = Query(
            raw_text="EU",
            normalized=NormalizedText(original="EU", normalized="eu"),
        )

        ctx = GenerationContext(
            query=query,
            context=ResolutionContext(),
            store=MockStore(),
            budget=10,
            trace=NullTraceSink(),
        )
        evidence = source.generate(ctx)

        assert len(evidence) >= 1
        assert evidence[0].source_name == "org_acronym"
        assert evidence[0].matched_field == "name.acronym"

    def test_all_uppercase_boosts_score(self):
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.org.sources.acronym import OrgAcronymSource

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                if value_norm == "eu":
                    return ["org/EU"]
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        source = OrgAcronymSource()

        query_upper = Query(
            raw_text="EU",
            normalized=NormalizedText(original="EU", normalized="eu"),
        )
        ctx_upper = GenerationContext(
            query=query_upper,
            context=ResolutionContext(),
            store=MockStore(),
            budget=10,
            trace=NullTraceSink(),
        )
        evidence_upper = source.generate(ctx_upper)
        assert evidence_upper[0].raw_score == 1.0

        query_mixed = Query(
            raw_text="Eu",
            normalized=NormalizedText(original="Eu", normalized="eu"),
        )
        ctx_mixed = GenerationContext(
            query=query_mixed,
            context=ResolutionContext(),
            store=MockStore(),
            budget=10,
            trace=NullTraceSink(),
        )
        evidence_mixed = source.generate(ctx_mixed)
        assert evidence_mixed[0].raw_score == 0.95


class TestAcronymPredicateTruthTable:
    """Truth table of ``is_acronym_like``."""

    # (input, expected, reason)
    _TABLE: ClassVar[list[tuple[str, bool, str]]] = [
        ("IMF", True, "upper 1.0, vowel 0.33"),
        ("imf", False, "upper 0.0 < 0.5"),
        ("NATO", True, "len 4 <= 5"),
        ("UN", True, "upper 1.0, len 2 <= 5"),
        ("un", False, "upper 0.0 < 0.5"),
        ("EU", True, "upper 1.0"),
        ("iMAC", True, "no first-character rule"),
        ("hello", False, "upper 0.0"),
        ("a", False, "len 1 < 2"),
        ("ABCDEFGHIJK", False, "len 11 > 10"),
        ("European Union", False, "upper ratio low + len > 10"),
        ("World Bank", False, "upper 0.22 < 0.5"),
    ]

    def test_loose_truth_table_resolution_side(self) -> None:
        from resolvekit._packs.org._acronym import is_acronym_like

        failures: list[str] = []
        for text, expected, reason in self._TABLE:
            got = is_acronym_like(text)
            if got is not expected:
                failures.append(f"{text!r}: expected {expected}, got {got} ({reason})")
        assert not failures, "\n".join(failures)
