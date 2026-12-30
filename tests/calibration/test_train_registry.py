"""Guard tests for calibration.train.ADAPTER_REGISTRY shape and callability.

These tests trip if adapter entries are added, removed, renamed, or replaced
without corresponding updates to the registry and this test file.
"""

from __future__ import annotations

import pytest

from resolvekit._core.model.entity import EntityRecord, NameRecord
from resolvekit.calibration.dataset import LabeledExample
from resolvekit.calibration.train import ADAPTER_REGISTRY, run_adapters
from tests.conftest import MockEntityStore


def _make_geo_store() -> MockEntityStore:
    """Small offline store with two countries, enough for synthetic adapter."""
    records: dict[str, EntityRecord] = {
        "country/USA": EntityRecord(
            entity_id="country/USA",
            entity_type="geo.country",
            canonical_name="United States of America",
            canonical_name_norm="united states of america",
            names=[
                NameRecord(value="USA", value_norm="usa", kind="alias"),
            ],
        ),
        "country/GBR": EntityRecord(
            entity_id="country/GBR",
            entity_type="geo.country",
            canonical_name="United Kingdom",
            canonical_name_norm="united kingdom",
            names=[],
        ),
        "country/DEU": EntityRecord(
            entity_id="country/DEU",
            entity_type="geo.country",
            canonical_name="Federal Republic of Germany",
            canonical_name_norm="federal republic of germany",
            names=[],
        ),
    }
    return MockEntityStore(entities=records)


def test_adapter_registry_geo_keys() -> None:
    assert sorted(ADAPTER_REGISTRY["geo"]) == [
        "cldr",
        "geonames",
        "multilingual_names",
        "synthetic",
        "wikidata",
    ]


def test_adapter_registry_org_keys() -> None:
    assert sorted(ADAPTER_REGISTRY["org"]) == ["synthetic", "wikidata"]


def test_adapter_registry_all_callable() -> None:
    assert all(callable(v) for d in ADAPTER_REGISTRY.values() for v in d.values())


def test_run_adapters_synthetic_geo_offline() -> None:
    store = _make_geo_store()
    examples = run_adapters("geo", ["synthetic"], store)
    assert len(examples) > 0
    for ex in examples:
        assert ex.source_adapter == "synthetic"
        assert ex.domain == "geo"
        assert ex.expected_entity_id in store.all_entity_ids()


@pytest.mark.parametrize(
    ("domain", "names", "known"),
    [("geo", ["synthetic", "cldrr"], "cldr"), ("places", ["synthetic"], "geo")],
)
def test_run_adapters_unknown_name_lists_the_known_ones(
    domain: str, names: list[str], known: str
) -> None:
    with pytest.raises(ValueError, match=f"'{known}'"):
        run_adapters(domain, names, _make_geo_store())


def test_run_adapters_propagates_adapter_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(**_: object) -> list[LabeledExample]:
        raise OSError("network down")

    monkeypatch.setitem(ADAPTER_REGISTRY["geo"], "cldr", fail)
    with pytest.raises(OSError, match="network down"):
        run_adapters("geo", ["synthetic", "cldr"], _make_geo_store())
