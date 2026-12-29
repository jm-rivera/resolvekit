"""Tests for an output that the resolved entity lacks.

Behaviour:
- A *known* code system absent from a specific entity gives None under
  on_missing "auto" (the bulk default) or "null", and raises under "raise".
- resolve(), snap() and views raise for one value under "auto".
- An attribute that some loaded entity has follows the same rules.
- A mistyped or unknown system raises UnknownCodeSystemError whatever
  on_missing is.

Test entity: ``EuropeanUnion`` (a continental union).  It resolves cleanly from
``geo.continental_unions`` but has no ``wikidata`` code.  ``wikidata`` is present
on plain countries (France is Q142) and in ``resolver.code_systems()``, making it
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


@pytest.fixture(scope="module")
def r_geo() -> Resolver:
    """Resolver over geo countries + continental unions.

    Both modules are needed: ``geo.countries`` supplies ``wikidata`` codes
    (and thus registers ``wikidata`` in ``code_systems()``); ``geo.continental_unions``
    is required for ``EuropeanUnion`` to resolve.
    """
    return Resolver.from_modules(module_ids=["geo.countries", "geo.continental_unions"])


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


# ``EuropeanUnion`` has only dcid, oecd:provider and undata codes.


def test_known_system_entity_lacks_it_default_on_missing_returns_none(
    r_geo: Resolver,
) -> None:
    """Default ``on_missing`` (``"auto"``) returns None for a known-but-absent code.

    pydeflate depends on this: it calls bulk with an explicit ``to=`` and keeps
    the bulk default.
    """
    assert "wikidata" in r_geo.code_systems()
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
    result = _bulk(r_geo, ["France"], to="wikidata", on_missing="auto")
    assert result == ["Q142"], f"Expected ['Q142'], got {result!r}"


def test_mixed_batch_known_system_some_present_some_absent(
    r_geo: Resolver,
) -> None:
    """Only the rows whose entity lacks the code are None."""
    result = _bulk(
        r_geo,
        ["France", "European Union"],
        to="wikidata",
        on_missing="auto",
    )
    assert result == ["Q142", None], f"Expected ['Q142', None], got {result!r}"


@pytest.mark.parametrize("on_missing", ["auto", "null", "raise"])
def test_typo_system_always_raises(r_geo: Resolver, on_missing: str) -> None:
    """A programmer error raises whatever ``on_missing`` is."""
    assert "wikidataxxx" not in r_geo.code_systems(), (
        "test precondition: 'wikidataxxx' must not be a real code system"
    )
    with pytest.raises(UnknownCodeSystemError):
        _bulk(r_geo, ["France"], to="wikidataxxx", on_missing=on_missing)
