"""Tests for ResolutionResult proxy attributes, explain(), to_dict(), to_json().

Covers result.explain() and proxy attributes on result.
"""

from __future__ import annotations

import json
import pickle
from datetime import date
from unittest.mock import patch

import pytest

from resolvekit import ResolutionError, Resolver
from resolvekit._core.errors_base import ExplainNotAvailableError
from resolvekit._core.model.entity import CodeRecord, EntityRecord
from resolvekit._core.model.result import ResolutionResult, ResolutionStatus


def _make_entity(
    *,
    entity_id: str = "country/USA",
    canonical_name: str = "United States",
    iso2: str | None = "US",
    iso3: str | None = "USA",
) -> EntityRecord:
    codes: list[CodeRecord] = []
    for system, value in (("iso2", iso2), ("iso3", iso3)):
        if value is not None:
            codes.append(
                CodeRecord(system=system, value=value, value_norm=value.lower())
            )
    return EntityRecord(
        entity_id=entity_id,
        entity_type="geo.country",
        canonical_name=canonical_name,
        canonical_name_norm=canonical_name.lower(),
        codes=codes,
    )


def _resolved_result(*, include_entity: bool = True) -> ResolutionResult:
    entity = _make_entity() if include_entity else None
    return ResolutionResult(
        status=ResolutionStatus.RESOLVED,
        entity_id="country/USA",
        entity=entity,
        score=0.99,
        pack_id="geo",
        query_text="United States",
    )


def _no_match_result() -> ResolutionResult:
    return ResolutionResult(
        status=ResolutionStatus.NO_MATCH,
        query_text="Atlantis",
    )


def test_result_iso3_via_entity_proxy() -> None:
    result = _resolved_result(include_entity=True)
    assert result.iso3 == result.entity.iso3  # type: ignore[union-attr]
    assert result.iso3 == "USA"


def test_result_iso2_via_entity_proxy() -> None:
    result = _resolved_result(include_entity=True)
    assert result.iso2 == result.entity.iso2  # type: ignore[union-attr]
    assert result.iso2 == "US"


def test_result_name_via_entity_proxy() -> None:
    result = _resolved_result(include_entity=True)
    assert result.name == "United States"


def test_result_flag_via_entity_proxy() -> None:
    result = _resolved_result(include_entity=True)
    # US flag = regional indicator U + S
    assert result.flag == "\U0001f1fa\U0001f1f8"


SHORTCUTS = ("iso2", "iso3", "name", "flag")


@pytest.fixture(scope="module")
def resolver():
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as instance:
        yield instance


@pytest.mark.parametrize("shortcut", SHORTCUTS)
def test_result_shortcuts_raise_when_detached(shortcut: str) -> None:
    """A resolved result with no entity and no resolver never reports None."""
    result = _resolved_result(include_entity=False)
    assert result.entity is None
    with pytest.raises(ResolutionError) as exc_info:
        getattr(result, shortcut)
    assert exc_info.value.status is ResolutionStatus.RESOLVED
    assert exc_info.value.hint


def test_shortcuts_read_the_entity_once_and_only_when_used(resolver) -> None:
    store = resolver._runner.store_for_domain("geo")
    # The first call reads what the decision itself needs.
    resolver.resolve("Germany")
    with patch.object(store, "get_entity", wraps=store.get_entity) as read:
        result = resolver.resolve("Germany")
        rows = resolver.bulk(values=["Germany", "Atlantis", None], to=None)
        repr(result), result._repr_html_(), result.to_json(), pickle.dumps(result)
        repr(rows), rows._repr_html_(), rows.unnest()
        read.assert_not_called()

        shortcuts = [getattr(result, name) for name in SHORTCUTS]
        assert shortcuts == ["DE", "DEU", "Germany", "\U0001f1e9\U0001f1ea"]
        read.assert_called_once()
    assert result.entity is None
    assert [row.iso3 for row in rows] == ["DEU", None, None]


def test_shortcuts_raise_when_the_record_is_missing(resolver) -> None:
    result = resolver.resolve("Germany").model_copy(
        update={"entity_id": "country/none"}
    )
    with pytest.raises(ResolutionError):
        _ = result.iso3


def test_reading_a_shortcut_leaves_the_result_unchanged(resolver) -> None:
    used, unused = resolver.resolve("Germany"), resolver.resolve("Germany")
    assert used.iso3 == "DEU"

    assert used == unused
    assert used.model_dump() == unused.model_dump()
    assert pickle.dumps(used) == pickle.dumps(unused)
    with pytest.raises(ResolutionError):
        _ = pickle.loads(pickle.dumps(used)).iso3
    copied = used.model_copy(update={"entity_id": "country/FRA"})
    assert copied.iso3 == "FRA"


def test_shortcuts_after_the_resolver_closes() -> None:
    with Resolver.from_modules(module_ids=["geo.countries"], warm=False) as closing:
        read, unread = closing.resolve("Germany"), closing.resolve("Germany")
        attached = closing.resolve("Germany", include_entity=True)
        missing = closing.resolve("Atlantis")
        assert read.iso3 == "DEU"

    assert read.iso2 == "DE"
    assert attached.iso3 == "DEU"
    assert missing.iso3 is None
    with pytest.raises(ResolutionError):
        _ = unread.iso3


def test_result_proxies_none_on_no_match() -> None:
    result = _no_match_result()
    assert result.iso2 is None
    assert result.iso3 is None
    assert result.name is None
    assert result.flag is None


def test_result_explain_raises_when_detached() -> None:
    result = _resolved_result()
    with pytest.raises(ExplainNotAvailableError):
        result.explain()


def test_result_explain_raises_with_default_hint() -> None:
    result = _resolved_result()
    with pytest.raises(ExplainNotAvailableError) as exc_info:
        result.explain()
    assert exc_info.value.hint is not None
    assert "resolver" in exc_info.value.hint


def test_result_explain_raises_when_query_text_none() -> None:
    """explain() raises ExplainNotAvailableError when query_text is None (no resolver)."""
    result = ResolutionResult(
        status=ResolutionStatus.RESOLVED,
        entity_id="country/USA",
        score=0.99,
    )
    with pytest.raises(ExplainNotAvailableError):
        result.explain()


def test_result_to_dict_contains_status() -> None:
    result = _resolved_result()
    d = result.to_dict()
    assert isinstance(d, dict)
    assert d["status"] == "resolved"


def test_result_to_dict_contains_entity_id() -> None:
    result = _resolved_result()
    assert result.to_dict()["entity_id"] == "country/USA"


def test_result_to_dict_writes_dates_as_text() -> None:
    entity = EntityRecord(
        entity_id="country/SSD",
        entity_type="geo.country",
        canonical_name="South Sudan",
        canonical_name_norm="south sudan",
        valid_from=date(2011, 7, 9),
    )
    result = _resolved_result().model_copy(update={"entity": entity})
    written = json.loads(json.dumps(result.to_dict()))
    assert written["entity"]["valid_from"] == "2011-07-09"


def test_result_to_json_round_trip() -> None:
    """to_json() produces valid JSON that round-trips the entity_id."""
    result = _resolved_result()
    raw = result.to_json()
    parsed = json.loads(raw)
    assert parsed["entity_id"] == "country/USA"
    assert parsed["status"] == "resolved"


def test_result_to_json_indent_produces_multiline() -> None:
    result = _resolved_result()
    raw = result.to_json(indent=2)
    assert "\n" in raw
    parsed = json.loads(raw)
    assert parsed["status"] == "resolved"


def test_result_to_dict_no_mutation() -> None:
    """to_dict() returns a copy that can be changed without changing the result."""
    result = _resolved_result()
    d = result.to_dict()
    d["status"] = "mutated"
    assert result.status == ResolutionStatus.RESOLVED


def test_result_resolver_private_attr_not_in_dump() -> None:
    result = _resolved_result()
    d = result.to_dict()
    assert "_explainer" not in d
    assert "_resolver" not in d
    assert "resolver" not in d


def test_result_resolver_private_attr_default_none() -> None:
    result = _resolved_result()
    assert result._explainer is None
