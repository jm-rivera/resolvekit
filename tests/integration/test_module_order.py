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
        assert "HMFoundation" in {
            candidate.entity_id for candidate in foundation.candidates
        }
        assert company.status is ResolutionStatus.RESOLVED
        assert company.entity_id == "figi/BBG001S5N9M6"
        results.append((foundation.to_dict(), company.to_dict()))

    assert results[0] == results[1] == results[2]
