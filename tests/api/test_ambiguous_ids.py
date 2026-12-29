"""An ambiguous result prints the IDs that ``entity()`` takes."""

import pytest

from resolvekit import Resolver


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


def test_candidates_that_are_not_printed_are_counted():
    rows = [{"id": str(i), "name": "Aster", "x": str(i)} for i in range(5)]
    with Resolver.from_records(
        rows, name="name", id="id", domain="s", cache=False
    ) as own:
        result = own.resolve("Aster")
        hidden = [c for c in result.candidates if c.entity_id not in repr(result)]
        assert hidden
        assert f"{len(hidden)} more" in repr(result)
