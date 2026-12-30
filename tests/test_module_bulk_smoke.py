"""The module-level calls that take a column."""

from __future__ import annotations

from unittest.mock import MagicMock, patch


def _make_resolver_mock() -> MagicMock:
    """Return a mock Resolver whose .bulk() returns a sentinel value."""
    mock_resolver = MagicMock()
    mock_resolver.bulk.return_value = ["USA"]
    return mock_resolver


def test_module_bulk_does_not_raise_type_error() -> None:
    """rk.bulk(values=[...], to='iso3') must not raise TypeError."""
    import resolvekit as rk

    mock_resolver = _make_resolver_mock()

    with patch("resolvekit._convenience._get_default", return_value=mock_resolver):
        rk.bulk(values=["United States"], to="iso3", fill_value="?")

    mock_resolver.bulk.assert_called_once()
    call_kwargs = mock_resolver.bulk.call_args.kwargs
    assert call_kwargs["values"] == ["United States"]
    assert call_kwargs["to"] == "iso3"
    assert call_kwargs["fill_value"] == "?"
    # include_entity is not an option of Resolver.bulk().
    assert "include_entity" not in call_kwargs


def test_the_column_is_the_first_argument() -> None:
    import resolvekit as rk

    assert rk.bulk(["Kenya"], to="iso3") == ["KEN"]
    assert rk.to("iso3").bulk(["Kenya"]) == ["KEN"]
    assert [m.entity_id for m in rk.parse_bulk(["In Kenya"])] == ["country/KEN"]
