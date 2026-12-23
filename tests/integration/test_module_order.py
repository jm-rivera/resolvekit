"""Regression tests for order-independent module selections."""

from pathlib import Path

import pytest

from resolvekit import Resolver
from resolvekit.core.engine.router import RoutingMode
from resolvekit.core.model import ResolutionStatus


@pytest.mark.integration
def test_org_resolution_is_independent_of_module_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    modules = [
        "org.providers",
        "org.lenders",
        "org.political_parties",
        "org.companies",
        "org.governments",
        "org.data_sources",
        "org.channels",
    ]
    permutations = [
        (modules, "shared-cache"),
        (modules[3:] + modules[:3], "shared-cache"),
        (modules[1:] + modules[:1], "fresh-cache"),
    ]

    results = []
    for module_ids, cache_name in permutations:
        monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / cache_name))
        with Resolver.from_modules(
            module_ids=module_ids, routing_mode=RoutingMode.EXPLICIT, warm=False
        ) as resolver:
            foundation = resolver.resolve(
                "H&M Foundation", as_result=True, domain="org"
            )
            company = resolver.resolve(
                "Abbott Laboratoris", as_result=True, domain="org"
            )

        assert foundation.status is ResolutionStatus.AMBIGUOUS
        # The duplicate record "HMFoundation" folds into the OECD provider.
        assert {candidate.entity_id for candidate in foundation.candidates} == {
            "org/oecd:agency:1612:1",
            "org/oecd:provider:1612",
        }
        assert company.status is ResolutionStatus.RESOLVED
        assert company.entity_id == "figi/BBG001S5N9M6"
        results.append((foundation.to_dict(), company.to_dict()))

    assert results[0] == results[1] == results[2]


@pytest.mark.integration
def test_closer_spelling_in_another_type_does_not_hide_lender() -> None:
    for modules in (["org.providers", "org.lenders"], ["org.lenders", "org.providers"]):
        with Resolver.from_modules(
            module_ids=modules, routing_mode=RoutingMode.EXPLICIT
        ) as resolver:
            result = resolver.resolve(
                "world trade rganisation",
                domain="org",
                context={"entity_types": ["org.lending_entity"]},
                as_result=True,
            )
            assert result.entity_id == "World_Trade_Organization"


def test_closest_eligible_spelling_excludes_farther_competitors() -> None:
    with Resolver.from_modules(
        module_ids=["org.lenders"], routing_mode=RoutingMode.EXPLICIT
    ) as resolver:
        result = resolver.resolve(
            "world bank ibr",
            domain="org",
            context={"entity_types": ["org.lending_entity"]},
            as_result=True,
        )
        assert result.entity_id == "World_Bank_IBRD"


@pytest.mark.parametrize(
    "discovery_order", [["zeta.mod", "alpha.mod"], ["alpha.mod", "zeta.mod"]]
)
def test_auto_mode_orders_third_party_modules_by_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, discovery_order: list[str]
) -> None:
    from types import SimpleNamespace

    from resolvekit.core import module_registry
    from resolvekit.core.api.loading import module_catalog

    available = {module_id: tmp_path / module_id for module_id in discovery_order}
    monkeypatch.setattr(module_catalog, "list_available_modules", lambda: available)
    monkeypatch.setattr(
        module_catalog, "_module_data_locally_available", lambda *_args: True
    )
    monkeypatch.setattr(
        module_registry,
        "load_module_metadata",
        lambda *_args, **_kwargs: SimpleNamespace(
            module_dependencies=[], is_overlay=False, base_module_ids=[]
        ),
    )
    monkeypatch.setattr(module_registry, "get_manifest_overrides", lambda: {})

    resolved = module_catalog._resolve_requested_module_paths(None)

    assert list(resolved) == ["alpha.mod", "zeta.mod"]
