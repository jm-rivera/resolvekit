"""An ambiguous result prints the IDs that ``entity()`` takes."""

import pytest

from resolvekit import Resolver, ResolverSpec
from resolvekit.specs import Modules, RecordSource


def test_a_printed_id_selects_its_candidate():
    with Resolver.lite() as resolver:
        result = resolver.resolve("Congo")
        printed = repr(result)
        shown = [c.entity_id for c in result.candidates if c.entity_id in printed]
        assert {"country/COD", "country/COG"} <= set(shown)
        assert [resolver.entity(i).entity_id for i in shown] == shown
        with pytest.raises(AttributeError, match=r"entity\(\)"):
            _ = result.refinement_hints


def test_a_shared_code_names_the_system_of_each_owner():
    rows = [
        {"id": "a", "name": "Aster", "x": "11", "y": "22"},
        {"id": "b", "name": "Birch", "x": "22", "y": "33"},
    ]
    with Resolver.from_records(
        rows, name="name", id="id", codes=["x", "y"], domain="s", cache=False
    ) as own:
        tied = own.resolve("22")
        for shown in (repr(tied), tied._repr_html_()):
            assert "s/a" in shown
            assert "'y'" in shown or "&#x27;y&#x27;" in shown
        assert own.resolve("22", from_system="y").entity_id == "s/a"


def test_an_id_that_two_domains_hold_is_printed_with_its_domain():
    projects = RecordSource(
        "projects", name="name", id="id", domain="projects", namespace="country"
    )
    spec = ResolverSpec(sources=[Modules(["geo.countries"]), projects])
    rows = [{"id": "KEN", "name": "Kenya"}]
    with Resolver.from_spec(spec, inputs={"projects": rows}) as own:
        printed = repr(own.resolve("Kenya"))
        for domain in ("geo", "projects"):
            assert f"country/KEN, domain={domain!r}" in printed
            assert own.entity("country/KEN", domain=domain) is not None


def test_a_cut_list_says_that_the_right_one_can_be_missing():
    rows = [{"id": str(i), "name": "Aster"} for i in range(12)]
    with Resolver.from_records(
        rows, name="name", id="id", domain="s", cache=False
    ) as own:
        result = own.resolve("Aster")
    assert len(result.candidates) < len(rows)
    for shown in (repr(result), result._repr_html_()):
        assert "not listed" in shown


def test_every_printed_ministry_has_its_country():
    """The country of an organization is in the data of another domain."""
    with Resolver.auto() as resolver:
        result = resolver.resolve("Ministry of Health")
        lines = [line for line in repr(result).splitlines() if "org/" in line]
        assert len(lines) == 5
        for candidate, line in zip(result.candidates, lines, strict=False):
            country = resolver.entity(candidate.entity_id).relations[0].target_id
            assert resolver.entity(country).canonical_name in line
        for hit in resolver.diagnostics.search("Ministry of Health"):
            entity = resolver.entity(hit.entity_id)
            if entity.relations:
                country = resolver.entity(entity.relations[0].target_id)
                assert hit.parent_name == country.canonical_name
