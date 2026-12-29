"""Geo stays in routing for dotted and mixed-case inputs.

Dotted abbreviations ("U.S.A.", "U.K.") and names with 50-74% capitals
("fRaNcE", "CHIna") earn the org acronym boost. ``geo_scoring_fn`` must keep geo
within the AutoRouter's ``SCORE_PREFERENCE_THRESHOLD`` of the org score.
"""

from __future__ import annotations

import pytest

from resolvekit.core.engine.router import SCORE_PREFERENCE_THRESHOLD
from resolvekit.packs.geo.routing import geo_scoring_fn
from resolvekit.packs.org.routing import org_scoring_fn


def _geo_stays_in_routing(text: str) -> bool:
    """True when geo survives the AutoRouter threshold against org."""
    geo = geo_scoring_fn(text, text.lower())
    org = org_scoring_fn(text, text.lower())
    max_score = max(geo, org)
    return geo >= max_score - SCORE_PREFERENCE_THRESHOLD


@pytest.mark.parametrize("text", ["U.S.A.", "U.S.A", "U.K.", "D.C.", "E.U."])
def test_dotted_initialism_keeps_geo_in_routing(text: str) -> None:
    assert _geo_stays_in_routing(text), (
        f"{text!r} dropped geo: geo={geo_scoring_fn(text, text.lower())}, "
        f"org={org_scoring_fn(text, text.lower())}"
    )


@pytest.mark.parametrize("text", ["fRaNcE", "CHIna", "SUDan", "FRANce", "KENya"])
def test_mixed_case_name_keeps_geo_in_routing(text: str) -> None:
    assert _geo_stays_in_routing(text), (
        f"{text!r} dropped geo: geo={geo_scoring_fn(text, text.lower())}, "
        f"org={org_scoring_fn(text, text.lower())}"
    )


@pytest.mark.parametrize("text", ["France", "FRANCE", "france", "USA", "United States"])
def test_standard_casing_keeps_geo_in_routing(text: str) -> None:
    assert _geo_stays_in_routing(text)


def test_lowercase_acronym_not_over_boosted() -> None:
    """A lowercase token is not acronym-shaped, so geo stays at the base score.

    The acronym boost needs at least 50% capitals, as org's does.
    """
    assert geo_scoring_fn("dprk", "dprk") == pytest.approx(0.5)
