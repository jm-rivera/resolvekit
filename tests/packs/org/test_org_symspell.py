"""Tests for OrgSymSpellSource."""

from dataclasses import replace

import pytest


class TestOrgSymSpellSource:
    def test_source_properties(self):
        from resolvekit._packs.org.sources.symspell import OrgSymSpellSource

        source = OrgSymSpellSource(dictionary_path=None)
        assert source.name == "org_symspell"

    def test_corrects_typo_in_org_name(self, tmp_path):
        pytest.importorskip("symspellpy")
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            EntityRecord,
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.org.sources.symspell import OrgSymSpellSource

        dict_path = tmp_path / "org_dict.txt"
        dict_path.write_text("world bank\nword bank\neuropean union\n")
        owners = {"world bank": "org/WorldBank", "word bank": "org/WordBank"}
        types = {"org/WorldBank": "org.bank", "org/WordBank": "org.library"}

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                return [owners[value_norm]] if value_norm in owners else []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {
                    entity_id: EntityRecord(
                        entity_id=entity_id,
                        entity_type=types[entity_id],
                        canonical_name=entity_id,
                        canonical_name_norm=entity_id.casefold(),
                    )
                    for entity_id in entity_ids
                }

        source = OrgSymSpellSource(dictionary_path=str(dict_path))
        query = Query(
            raw_text="Wrold Bank",
            normalized=NormalizedText(original="Wrold Bank", normalized="wrold bank"),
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
        assert evidence[0].source_name == "org_symspell"
        assert evidence[0].matched_field == "symspell_correction"
        assert evidence[0].signals == {"symspell_edit_distance": 1.0}

        # The closest spelling is of another type, so the next one counts.
        typed = replace(
            ctx, context=ResolutionContext(entity_types=frozenset({"org.library"}))
        )
        assert [one.entity_id for one in source.generate(typed)] == ["org/WordBank"]

    def test_no_symspell_returns_empty(self):
        """Without a dictionary path the source returns nothing."""
        from resolvekit._core.explain import NullTraceSink
        from resolvekit._core.model import (
            GenerationContext,
            NormalizedText,
            Query,
            ResolutionContext,
        )
        from resolvekit._core.store import EntityStore
        from resolvekit._packs.org.sources.symspell import OrgSymSpellSource

        class MockStore(EntityStore):
            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value_norm):
                return []

            def lookup_name_exact(self, value_norm, name_kinds=None):
                return []

            def search_fulltext(self, query_norm, fields=None, limit=10):
                return []

            def bulk_get_entities(self, entity_ids):
                return {}

        source = OrgSymSpellSource(dictionary_path=None)
        query = Query(
            raw_text="Test",
            normalized=NormalizedText(original="Test", normalized="test"),
        )

        ctx = GenerationContext(
            query=query,
            context=ResolutionContext(),
            store=MockStore(),
            budget=10,
            trace=NullTraceSink(),
        )
        evidence = source.generate(ctx)

        assert len(evidence) == 0
