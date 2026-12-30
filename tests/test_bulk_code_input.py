"""Public coverage for explicit code lookups in bulk."""

import pytest

from resolvekit import Resolver
from resolvekit._core.model import ReasonCode


def test_explicit_code_work_is_shared_by_duplicate_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        store = resolver._runner.store_for_domain("geo")
        original_lookup = store.lookup_code
        calls: list[tuple[str, str]] = []

        def lookup(system: str, value: str) -> list[str]:
            calls.append((system, value))
            return original_lookup(system, value)

        monkeypatch.setattr(store, "lookup_code", lookup)
        result = resolver.bulk(values=["us", "us", "CA", "us"], from_system="iso2")
        assert [row.entity_id for row in result.source] == [
            "country/USA",
            "country/USA",
            "country/CAN",
            "country/USA",
        ]
        assert all(
            row.reasons == (ReasonCode.EXACT_CODE_MATCH,) for row in result.source
        )
        assert all(row.entity is None for row in result.source)
        assert calls == [("iso2", "us"), ("iso2", "ca")]


def test_explicit_code_projects_hydrated_records() -> None:
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as resolver:
        options = {"values": ["US", "unknown"], "from_system": "iso2"}
        found = resolver.bulk(to="iso3", on_no_match="null", **options)
        assert found == resolver.bulk(**options).to("iso3") == ["USA", None]
