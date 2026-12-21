"""Multi-pack runner: empty pack IDs and padded-CIK lookups across packs."""

import pytest

from resolvekit.core.api.query.codes import CodeLookup
from resolvekit.core.engine import HybridRouter
from resolvekit.core.engine.multi_runner import MultiPackRunner
from resolvekit.core.explain import NullTraceSink
from resolvekit.core.model import ResolutionContext
from resolvekit.core.store import EntityStore
from resolvekit.packs.org import OrgPack


class _CodeStore(EntityStore):
    def __init__(self, codes: dict[str, str]):
        self._codes = codes

    def get_entity(self, entity_id):
        return None

    def lookup_code(self, system, value_norm):
        if system == "sec:cik" and value_norm in self._codes:
            return [self._codes[value_norm]]
        return []

    def code_systems(self):
        return frozenset({"sec:cik"})

    def lookup_name_exact(self, value_norm, name_kinds=None):
        return []

    def search_fulltext(self, query_norm, fields=None, limit=10):
        return []

    def bulk_get_entities(self, entity_ids):
        return {}


def _runner(first: dict[str, str], second: dict[str, str]) -> MultiPackRunner:
    return MultiPackRunner(
        router=HybridRouter(packs=["org_a", "org_b"]),
        packs={"org_a": OrgPack(), "org_b": OrgPack()},
        stores={"org_a": _CodeStore(first), "org_b": _CodeStore(second)},
        trace_sink=NullTraceSink(),
    )


def _lookup(runner: MultiPackRunner, value: str) -> list[str]:
    hits, _ = runner._exact_code_matches(
        "sec:cik", value, ResolutionContext(), pack_filter=None, deadline=None
    )
    return [entity_id for _, entity_id in hits]


def test_store_for_domain_rejects_empty_pack_id():
    runner = _runner({}, {})
    with pytest.raises(ValueError, match="non-empty"):
        runner.store_for_domain("")


@pytest.mark.parametrize("value", ["320193", " 320193 "])
def test_short_cik_is_not_shadowed_by_another_packs_padded_key(value):
    runner = _runner({"320193": "org/short"}, {"0000320193": "org/padded"})
    assert _lookup(runner, value) == ["org/short"]


def test_padded_cik_found_when_no_pack_stores_the_short_key():
    runner = _runner({"0000320193": "org/padded"}, {})
    assert _lookup(runner, "320193") == ["org/padded"]


class _CustomBackend:
    """Duck-typed backend outside the staged runners, with per-pack codes."""

    def __init__(self, codes: dict[str, dict[str, str]]):
        self._codes = codes
        self.available_packs = frozenset(codes)

    def normalize_code_value(self, system, value, *, pack_filter=None):
        return value.strip()

    def lookup_code(self, system, value_norm, *, pack_filter=None):
        packs = self._codes if pack_filter is None else pack_filter
        return [
            self._codes[pack][value_norm]
            for pack in sorted(packs)
            if value_norm in self._codes[pack]
        ]


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        ({"320193": "org/short"}, ["org/short"]),
        ({}, ["org/padded"]),
    ],
)
def test_custom_backend_keeps_short_cik_authoritative(first, expected):
    backend = _CustomBackend({"org_a": first, "org_b": {"0000320193": "org/padded"}})
    hits, _ = CodeLookup(runner=backend)._matches(  # type: ignore[arg-type]
        "sec:cik", " 320193", ResolutionContext(), domains=None, deadline=None
    )
    assert [entity_id for _, entity_id in hits] == expected
