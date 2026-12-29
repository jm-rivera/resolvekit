"""Tests for an output that the resolved entity lacks.

Behaviour:
- A *known* code system absent from a specific entity → None under on_missing
  "auto" (bulk default) or "null"; raises under on_missing="raise".
- resolve(), snap() and views raise for one value under "auto".
- An attribute that some loaded entity has follows the same rules.
- A *typo'd* / completely unknown system → raises UnknownCodeSystemError
  regardless of on_missing.

Test entity: ``EuropeanUnion`` (a continental union).  It resolves cleanly from
``geo.continental_unions`` but has no ``wikidata`` code.  ``wikidata`` is present
on plain countries (France → Q142) and in ``resolver.code_systems()``, making it
a deterministic known-but-absent system for this entity.
"""

from __future__ import annotations

from functools import partial

import pytest

from resolvekit import Resolver
from resolvekit.core.api.bulk import _bulk_dispatch
from resolvekit.core.api.output_spec import UNSET
from resolvekit.core.errors import (
    OutputMissingError,
    UnknownCodeSystemError,
    UnknownOutputError,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def r_geo() -> Resolver:
    """Resolver over geo countries + continental unions.

    Both modules are needed: ``geo.countries`` supplies ``wikidata`` codes
    (and thus registers ``wikidata`` in ``code_systems()``); ``geo.continental_unions``
    is required for ``EuropeanUnion`` to resolve.
    """
    return Resolver.from_modules(module_ids=["geo.countries", "geo.continental_unions"])


# ---------------------------------------------------------------------------
# Helper — call _bulk_dispatch with sensible defaults.
# ---------------------------------------------------------------------------


def _bulk(
    resolver: Resolver,
    values: list[str],
    *,
    to: object = UNSET,
    on_missing: str = "auto",
    output: str = "series",
) -> object:
    return _bulk_dispatch(
        resolver=resolver,
        values=values,
        to=to,
        output_spec=None,
        on_missing=on_missing,
        output=output,
        domain=None,
        context=None,
        from_system=None,
        not_found="null",
        on_error="raise",
        on_ambiguous="null",
    )


# ---------------------------------------------------------------------------
# (1) Known code system, entity lacks it — on_missing governs the outcome.
# ---------------------------------------------------------------------------
#
# System under test: ``wikidata``.
#   - Present in ``r_geo.code_systems()`` (registered via geo.countries packs).
#   - Absent from ``EuropeanUnion`` (only has dcid, oecd:provider, undata).
#   - Present on plain countries: France → Q142.


def test_known_system_entity_lacks_it_default_on_missing_returns_none(
    r_geo: Resolver,
) -> None:
    """Default ``on_missing`` (``"auto"``) returns None for a known-but-absent code.

    This is the load-bearing case for pydeflate: it calls bulk with an explicit
    ``to=`` and ``on_missing`` inherits the bulk default (``"auto"`` → null).
    Before the fix, this raised ``UnknownCodeSystemError`` and aborted the batch.
    """
    # Sanity: wikidata IS known to the resolver.
    assert "wikidata" in r_geo.code_systems()
    # Sanity: EuropeanUnion resolves but lacks wikidata.
    eu = r_geo.resolve("European Union", include_entity=True)
    assert eu.entity is not None
    assert "wikidata" not in eu.entity.codes_dict

    result = _bulk(r_geo, ["European Union"], to="wikidata", on_missing="auto")
    assert result == [None], f"Expected [None], got {result!r}"


def test_known_system_entity_lacks_it_explicit_null_returns_none(
    r_geo: Resolver,
) -> None:
    """Explicit ``on_missing='null'`` returns None for a known-but-absent code."""
    result = _bulk(r_geo, ["European Union"], to="wikidata", on_missing="null")
    assert result == [None], f"Expected [None], got {result!r}"


@pytest.mark.parametrize("to", ["wikidata", "iso3", "flag", "name:xx", ["iso3"]])
def test_output_that_the_entity_lacks_follows_one_rule(r_geo: Resolver, to) -> None:
    """Every kind of output follows the same miss policy in every call."""
    bulk = partial(r_geo.bulk, values=["European Union"], to=to)
    assert bulk(on_missing="null") == [None]
    calls = [
        lambda: bulk(on_missing="raise"),
        lambda: r_geo.resolve("European Union", to=to),
        lambda: r_geo.to(to).resolve("European Union"),
    ]
    if isinstance(to, str):  # snap() takes one name.
        snap = partial(r_geo.snap, query="European Union", candidates=["EuropeanUnion"])
        calls.append(lambda: snap(to=to))
    for call in calls:
        with pytest.raises(OutputMissingError) as raised:
            call()
        assert raised.value.entity_id == "EuropeanUnion"


def test_an_attribute_follows_the_same_rule_as_a_code(r_geo: Resolver) -> None:
    rows = [{"iso3": "FRA", "gdp": 3.2, "eu": False}]
    with r_geo.augment(
        rows, link_on=["iso3"], add_attrs=["gdp", "eu"], cache=False
    ) as resolver:
        values = ["France", "Germany"]
        assert resolver.resolve("France", to="gdp") == 3.2
        assert resolver.resolve("France", to="eu") is False
        assert resolver.bulk(values=values, to="gdp") == [3.2, None]
        assert resolver.bulk(values=values, to="gdp", on_missing="null") == [3.2, None]
        # A chain and a view return text.
        chain = ["gdp", "iso3"]
        assert resolver.bulk(values=values, to=chain) == ["3.2", "DEU"]
        assert resolver.to("gdp").bulk(values=values) == ["3.2", None]
        for call in (
            lambda: resolver.bulk(values=values, to="gdp", on_missing="raise"),
            lambda: resolver.resolve("Germany", to="gdp"),
            lambda: resolver.to("gdp").resolve("Germany"),
        ):
            with pytest.raises(OutputMissingError):
                call()
        with pytest.raises(UnknownCodeSystemError) as unknown:
            resolver.bulk(values=["Germany"], to="gpd", on_missing="null")
        assert "gdp" in unknown.value.available
        with pytest.raises(UnknownOutputError):
            resolver.to("gpd")


def test_default_output_can_be_an_attribute_of_your_records() -> None:
    with Resolver.from_records(
        [{"name": "Aster Boats", "fleet": 7}, {"name": "Birch Boats", "fleet": None}],
        name="name",
        attrs=["fleet"],
        default_to="fleet",
        cache=False,
        warm=False,
    ) as resolver:
        assert resolver.resolve("Aster Boats") == "7"
        with pytest.raises(OutputMissingError):
            resolver.resolve("Birch Boats")


def test_an_attribute_that_only_another_domain_has_is_known() -> None:
    with Resolver.from_modules(
        module_ids=["geo.countries", "org.institutions"], warm=False
    ) as resolver:
        provider = {"values": ["959"], "from_system": "oecd:provider"}
        assert resolver.bulk(**provider, to="name") != [None]
        assert resolver.bulk(**provider, to="centroid_lat") == [None]


def test_known_system_present_on_other_entity_still_resolves(
    r_geo: Resolver,
) -> None:
    """wikidata resolves normally on entities that have it (France → Q142)."""
    result = _bulk(r_geo, ["France"], to="wikidata", on_missing="auto")
    assert result == ["Q142"], f"Expected ['Q142'], got {result!r}"


def test_mixed_batch_known_system_some_present_some_absent(
    r_geo: Resolver,
) -> None:
    """A batch mixing entities that have / lack the code returns None only for
    the missing ones, not for the whole batch."""
    result = _bulk(
        r_geo,
        ["France", "European Union"],
        to="wikidata",
        on_missing="auto",
    )
    assert result == ["Q142", None], f"Expected ['Q142', None], got {result!r}"


# ---------------------------------------------------------------------------
# (2) Typo / genuinely unknown system — always raises, on_missing is irrelevant.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("on_missing", ["auto", "null", "raise"])
def test_typo_system_always_raises(r_geo: Resolver, on_missing: str) -> None:
    """A system name that is not in ``code_systems()`` raises regardless of
    ``on_missing``.  This ensures the change does not swallow programmer errors."""
    assert "wikidataxxx" not in r_geo.code_systems(), (
        "test precondition: 'wikidataxxx' must not be a real code system"
    )
    with pytest.raises(UnknownCodeSystemError):
        _bulk(r_geo, ["France"], to="wikidataxxx", on_missing=on_missing)
