"""Tests for Resolver.parse() and the module-level rk.parse() wrapper.

Uses the ``parse_geo_resolver`` fixture (Kenya, Somalia, USA, GBR) to verify
that parse() works on a normally-constructed resolver.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from resolvekit._core.api.resolver import Resolver


def test_parse_happy_path(parse_geo_resolver: Resolver) -> None:
    """parse() detects Kenya and Somalia with correct raw-input offsets."""
    text = "drought in northern Kenya and parts of Somalia"
    result = parse_geo_resolver.parse(text)

    surfaces = {e.surface for e in result}
    assert "Kenya" in surfaces, f"Expected 'Kenya' in surfaces, got: {surfaces}"
    assert "Somalia" in surfaces, f"Expected 'Somalia' in surfaces, got: {surfaces}"

    for e in result:
        # Offsets index the raw input
        assert text[e.start : e.end] == e.surface, (
            f"offset mismatch: text[{e.start}:{e.end}]={text[e.start : e.end]!r} "
            f"!= surface={e.surface!r}"
        )
        assert e.score is not None, "resolved entity must have a score float"
        assert isinstance(e.score, float), "score must be float"

    starts = [e.start for e in result]
    assert starts == sorted(starts), f"entities not sorted by start: {starts}"


def test_parse_entity_ids_are_set(parse_geo_resolver: Resolver) -> None:
    text = "Kenya and Somalia"
    result = parse_geo_resolver.parse(text)

    entity_ids = {e.entity_id for e in result}
    assert "country/KEN" in entity_ids, f"Expected country/KEN in {entity_ids}"
    assert "country/SOM" in entity_ids, f"Expected country/SOM in {entity_ids}"


def test_parse_include_nil_false_default(parse_geo_resolver: Resolver) -> None:
    result = parse_geo_resolver.parse("xyz_no_match_999")
    assert all(e.entity_id is not None for e in result.entities), (
        "expected no NIL (entity_id=None) in default result"
    )


def test_parse_include_nil_surfaces_no_match(parse_geo_resolver: Resolver) -> None:
    """include_nil=True returns no fewer entities than the default."""
    text = "Kenya and Somalia"
    result_nil = parse_geo_resolver.parse(text, include_nil=True)
    result_def = parse_geo_resolver.parse(text, include_nil=False)

    assert len(result_nil) >= len(result_def)


def test_parse_dropped_spans_always_present(parse_geo_resolver: Resolver) -> None:
    result = parse_geo_resolver.parse("Kenya")
    assert isinstance(result.dropped_spans, list)


def test_parse_to_pivot_sets_output(parse_geo_resolver: Resolver) -> None:
    text = "Kenya and Somalia"
    result = parse_geo_resolver.parse(text, to="iso3")

    for e in result:
        if e.entity_id == "country/KEN":
            assert e.output == "KEN", f"Expected KEN, got {e.output!r}"
        elif e.entity_id == "country/SOM":
            assert e.output == "SOM", f"Expected SOM, got {e.output!r}"


def test_parse_nil_output_is_none(parse_geo_resolver: Resolver) -> None:
    text = "Kenya"
    result = parse_geo_resolver.parse(text, to="iso3", include_nil=True)
    for e in result:
        if e.entity_id is None:
            assert e.output is None, f"NIL span output should be None, got {e.output!r}"


def test_parse_explain_survives_pivot_replace(parse_geo_resolver: Resolver) -> None:
    """explain() still works after to=.

    dataclasses.replace keeps the same ResolutionResult object.
    """
    text = "Kenya"
    result = parse_geo_resolver.parse(text, to="iso3")
    for e in result:
        if e.entity_id is not None:
            scorecard = e.resolution.explain()
            assert scorecard is not None, "explain() should return a Scorecard"


def test_parse_to_dataframe_has_to_column(parse_geo_resolver: Resolver) -> None:
    pytest.importorskip("pandas")
    text = "Kenya and Somalia"
    result = parse_geo_resolver.parse(text, to="iso3")
    df = result.to_dataframe()
    assert "to" in df.columns, f"Expected 'to' column, got: {df.columns.tolist()}"


def test_module_level_parse_attribute_accessible() -> None:
    import resolvekit as rk

    assert callable(rk.parse), "rk.parse must be callable"
    assert callable(rk.parse_bulk), "rk.parse_bulk must be callable"


def test_module_level_parse_returns_parse_result(
    parse_geo_resolver: Resolver, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Module-level rk.parse() wraps the default resolver's parse().

    The default resolver is patched, so the bundled geo build is not needed.
    """
    import resolvekit as rk
    import resolvekit._convenience as _cv

    monkeypatch.setattr(_cv, "_default", parse_geo_resolver)
    result = rk.parse("Kenya and Somalia")
    surfaces = {e.surface for e in result}
    assert "Kenya" in surfaces


def test_parse_domain_pinning_restricts_to_pack(
    parse_geo_resolver: Resolver,
) -> None:
    """The fixture has only geo, so this checks that domain= is accepted."""
    text = "Kenya and Somalia"
    result = parse_geo_resolver.parse(text, domain="geo")
    for e in result:
        assert e.pack_id == "geo", f"Expected pack_id='geo', got {e.pack_id!r}"


def test_parse_closed_resolver_raises(parse_geo_datapack: Any) -> None:
    from resolvekit._core.api.resolver import Resolver

    r = Resolver.from_datapacks(datapack_paths=[parse_geo_datapack])
    r.close()
    with pytest.raises(RuntimeError, match="closed"):
        r.parse("Kenya")


def test_parse_offsets_correct_after_casefold_expansion_token(
    parse_geo_resolver: Resolver,
) -> None:
    """Offsets stay exact after a token with ß.

    Casefold turns ß into ss, so the normalized text is longer than raw.
    """
    text = "Weiß lives in Kenya"
    result = parse_geo_resolver.parse(text)

    kenya_entities = [e for e in result if e.surface == "Kenya"]
    assert kenya_entities, (
        f"Expected 'Kenya' in parse result; got {[e.surface for e in result]}"
    )

    for e in kenya_entities:
        recovered = text[e.start : e.end]
        assert recovered == e.surface, (
            f"Offset mismatch after Weiß: text[{e.start}:{e.end}]={recovered!r} "
            f"!= surface={e.surface!r}"
        )
    kenya_hit = kenya_entities[0]
    assert kenya_hit.start > text.index("Weiß"), (
        "Kenya entity must start after the Weiß token"
    )


def test_parse_finds_whole_names_of_institutions() -> None:
    from resolvekit._core.api.resolver import Resolver

    text = (
        "The European Union funds the African Development Bank (AfDB)"
        " and the\nCaribbean Community, with the"
        " U.S. Department of Agriculture (USDA) and the"
        " United States Environmental Protection Agency (EPA)."
    )
    with Resolver.auto(warm=False) as resolver:
        found = [(e.surface, e.entity_id) for e in resolver.parse(text)]
    assert found == [
        ("European Union", "EuropeanUnion"),
        ("African Development Bank (AfDB)", "org/oecd:provider:913"),
        ("Caribbean Community", "undata-geo/G00500130"),
        ("U.S. Department of Agriculture (USDA)", "org/oecd:agency:USA:2"),
        (
            "United States Environmental Protection Agency (EPA)",
            "org/oecd:agency:USA:32",
        ),
    ]
