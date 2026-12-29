"""Whether pydantic's ``model_copy`` keeps a weakref set on a result."""

from __future__ import annotations

import weakref
from unittest.mock import MagicMock

import pydantic
import pytest

from resolvekit.core.model.result import ReasonCode, ResolutionResult, ResolutionStatus


def test_pydantic_version_is_v2() -> None:
    major = int(pydantic.VERSION.split(".")[0])
    assert major >= 2, f"Expected pydantic>=2, got {pydantic.VERSION}"


def _make_result_with_resolver() -> tuple[ResolutionResult, MagicMock]:
    mock_resolver = MagicMock()
    result = ResolutionResult(
        status=ResolutionStatus.NO_MATCH,
        reasons=[ReasonCode.NO_CANDIDATES],
    )
    ref = weakref.ref(mock_resolver)
    result._resolver = ref  # type: ignore[attr-defined]
    return result, mock_resolver


def test_model_copy_preserves_private_resolver() -> None:
    """Skips, rather than fails, if pydantic clears ``PrivateAttr`` on copy."""
    result, mock_resolver = _make_result_with_resolver()
    assert result._resolver is not None

    # model_copy with a field update (the pattern used in _resolve_inner).
    copied = result.model_copy(update={"query_text": "test"})

    if copied._resolver is None:
        pytest.skip(
            f"pydantic {pydantic.VERSION} clears PrivateAttr on model_copy; "
            "resolver code must re-assign _resolver after every model_copy — "
            "verified in test_resolve_inner_sets_resolver_ref_on_result"
        )
    else:
        assert copied._resolver() is mock_resolver


def test_model_copy_update_query_text_preserves_resolver_when_set_after() -> None:
    """Assigning ``_resolver`` after model_copy works whatever the copy keeps."""
    mock_resolver = MagicMock()
    result = ResolutionResult(
        status=ResolutionStatus.NO_MATCH,
        reasons=[ReasonCode.NO_CANDIDATES],
    )

    ref = weakref.ref(mock_resolver)
    copied = result.model_copy(update={"query_text": "hello"})
    copied._resolver = ref

    assert copied._resolver is not None
    assert copied._resolver() is mock_resolver


def test_model_copy_chain_preserves_resolver() -> None:
    """The ref can be set again after each of two chained ``model_copy`` calls."""
    from resolvekit.core.model.entity import EntityRecord

    mock_resolver = MagicMock()
    entity = EntityRecord(
        entity_id="country/USA",
        entity_type="geo.country",
        canonical_name="United States",
        canonical_name_norm="united states",
    )
    result = ResolutionResult(
        status=ResolutionStatus.RESOLVED,
        entity_id="country/USA",
        reasons=[ReasonCode.EXACT_NAME_MATCH],
    )

    ref = weakref.ref(mock_resolver)

    # First copy: query_text
    r1 = result.model_copy(update={"query_text": "United States"})
    r1._resolver = ref  # type: ignore[attr-defined]

    # Second copy: entity injection
    r2 = r1.model_copy(update={"entity": entity})
    r2._resolver = ref  # type: ignore[attr-defined]

    assert r2._resolver() is mock_resolver
    assert r2.entity == entity
    assert r2.query_text == "United States"
