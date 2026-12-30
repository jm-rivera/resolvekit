"""Tests for short-input guards on the exact geo sources.

Single-letter inputs, lowercase short alpha, and degenerate tokens ("na",
"null", "#N/A") must never resolve to countries without an explicit geo
entity_type hint. Uppercase ISO codes (US, GBR) and hinted lowercase resolve
as normal.
"""

import pytest

from resolvekit._core.explain import MemoryTraceSink
from resolvekit._core.model import GenerationContext, ResolutionContext
from resolvekit._packs.geo.sources.exact_code import GeoExactCodeSource
from resolvekit._packs.geo.sources.exact_name import GeoExactNameSource
from tests.conftest import MockEntityStore, make_query


@pytest.fixture
def code_store() -> MockEntityStore:
    """Mock store with a representative spread of geo codes."""
    return MockEntityStore(
        codes={
            ("iso2", "us"): ["country/USA"],
            ("iso2", "gb"): ["country/GBR"],
            ("iso2", "it"): ["country/ITA"],
            ("iso2", "in"): ["country/IND"],
            ("iso2", "na"): ["country/NAM"],
            ("iso2", "no"): ["country/NOR"],
            ("iso2", "nu"): ["country/NIU"],
            ("iso3", "usa"): ["country/USA"],
            ("iso3", "gbr"): ["country/GBR"],
            ("iso3", "ita"): ["country/ITA"],
            # Short inputs can hit these real length-1 ITU codes by accident.
            ("uicalphabeticalcountrycode", "a"): ["country/AUT"],
            ("uicalphabeticalcountrycode", "i"): ["country/ITA"],
            ("uicalphabeticalcountrycode", "f"): ["country/FRA"],
        },
    )


def _generate(source, store, raw_text, trace, context=None, normalized=None):
    """Run GeoExactCodeSource.generate() for `raw_text`."""
    query = make_query(raw_text, normalized=normalized)
    ctx = GenerationContext(
        query=query,
        context=context or ResolutionContext(),
        store=store,
        budget=10,
        trace=trace,
    )
    return source.generate(ctx)


class TestUppercaseShortInputsStillResolve:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("US", "country/USA"),
            ("GB", "country/GBR"),
            ("IT", "country/ITA"),
            ("IN", "country/IND"),
            # "NA" is left out. It marks a missing value, see
            # TestDegenerateTokensAlwaysBlocked.
            ("NO", "country/NOR"),
            ("NU", "country/NIU"),
            ("USA", "country/USA"),
            ("GBR", "country/GBR"),
            ("ITA", "country/ITA"),
        ],
    )
    def test_uppercase_iso_resolves(self, raw, expected, code_store, null_trace):
        source = GeoExactCodeSource()
        evidence = _generate(source, code_store, raw, null_trace)

        assert len(evidence) == 1
        assert evidence[0].entity_id == expected
        assert evidence[0].raw_score == 1.0


class TestDegenerateTokensAlwaysBlocked:
    @pytest.mark.parametrize(
        "raw",
        ["NA", "Na", "na", "NULL", "null", "N/A", "n/a", "#N/A", "NaN", "TBD", "--"],
    )
    @pytest.mark.parametrize("source_cls", [GeoExactCodeSource, GeoExactNameSource])
    def test_degenerate_blocked_no_context(self, source_cls, raw, code_store):
        trace = MemoryTraceSink()
        evidence = _generate(source_cls(), code_store, raw, trace)
        assert evidence == []
        assert [event.data["reason"] for event in trace.get_events()] == ["short_input"]

    @pytest.mark.parametrize("raw", ["NA", "NULL", "#N/A", "NaN"])
    def test_degenerate_blocked_even_with_context(self, raw, code_store, null_trace):
        source = GeoExactCodeSource()
        ctx = ResolutionContext(entity_types=frozenset({"geo.country"}))
        evidence = _generate(source, code_store, raw, null_trace, context=ctx)
        assert evidence == []


class TestLowercaseShortInputsBlocked:
    @pytest.mark.parametrize(
        "raw",
        [
            "us",
            "gb",
            "it",
            "in",
            "no",
            "nu",
            "usa",
            "gbr",
            "ita",
            "uS",  # mixed-case
            "Us",  # mixed-case
        ],
    )
    def test_lowercase_no_hint_blocked(self, raw, code_store, null_trace):
        source = GeoExactCodeSource()
        evidence = _generate(source, code_store, raw, null_trace)
        assert evidence == [], (
            f"{raw!r} resolved without a hint — stopword/lowercase bypass must be off"
        )


class TestSingleLetterCodesBlocked:
    @pytest.mark.parametrize("raw", ["A", "I", "F", "a", "i", "f"])
    def test_single_letter_blocked(self, raw, code_store, null_trace):
        source = GeoExactCodeSource()
        evidence = _generate(source, code_store, raw, null_trace)
        assert evidence == []


class TestContextHintOptsIn:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("us", "country/USA"),
            ("in", "country/IND"),
            ("no", "country/NOR"),
            # A hint admits uppercase single letters. All-caps is the ITU/UIC
            # casing, so "I" reads as the code for Italy.
            ("A", "country/AUT"),
            ("I", "country/ITA"),
            ("F", "country/FRA"),
            ("US", "country/USA"),
        ],
    )
    def test_with_country_context_resolves(self, raw, expected, code_store, null_trace):
        source = GeoExactCodeSource()
        ctx = ResolutionContext(entity_types=frozenset({"geo.country"}))
        evidence = _generate(source, code_store, raw, null_trace, context=ctx)

        assert len(evidence) == 1
        assert evidence[0].entity_id == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "i",
            "a",
            "f",
        ],
    )
    def test_single_lowercase_letter_blocked_even_with_hint(
        self, raw, code_store, null_trace
    ):
        """A geo entity_type hint does not admit a single lowercase letter.

        "i", "a" and "f" are also English words. Capitals follow the ITU/UIC
        code casing, so the hint admits "I", "A" and "F".
        """
        source = GeoExactCodeSource()
        ctx = ResolutionContext(entity_types=frozenset({"geo.country"}))
        evidence = _generate(source, code_store, raw, null_trace, context=ctx)
        assert evidence == [], (
            f"{raw!r} resolved despite being a single lowercase letter with a hint"
        )

    def test_degenerate_blocked_even_with_hint(self, code_store, null_trace):
        """A geo hint does not admit a degenerate token such as "NA".

        The degenerate check runs first in short_input_blocked.
        """
        source = GeoExactCodeSource()
        ctx = ResolutionContext(entity_types=frozenset({"geo.country"}))
        evidence = _generate(source, code_store, "NA", null_trace, context=ctx)
        assert evidence == [], "'NA' must remain blocked even with a geo hint"

    def test_unrelated_entity_types_do_not_opt_in(self, code_store, null_trace):
        """A non-geo entity_type hint does not bypass the short-input gate.

        "us" is a lowercase ISO2 code that is also a common English stopword.
        Without a geo entity_type hint the short-input gate must suppress it,
        regardless of other entity_types the caller may pass.
        """
        source = GeoExactCodeSource()
        ctx = ResolutionContext(entity_types=frozenset({"org.company"}))
        evidence = _generate(source, code_store, "us", null_trace, context=ctx)
        assert evidence == [], (
            "'us' should not resolve when only a non-geo entity_type is hinted"
        )


class TestNonShortInputsUnaffected:
    def test_iso_numeric_unaffected(self, null_trace):
        store = MockEntityStore(codes={("iso_numeric", "840"): ["country/USA"]})
        source = GeoExactCodeSource()
        evidence = _generate(source, store, "840", null_trace)
        assert len(evidence) == 1
        assert evidence[0].entity_id == "country/USA"

    def test_dcid_unaffected(self, null_trace):
        store = MockEntityStore(codes={("dcid", "country/usa"): ["country/USA"]})
        source = GeoExactCodeSource()
        evidence = _generate(
            source, store, "country/USA", null_trace, normalized="country/usa"
        )
        assert len(evidence) == 1
        assert evidence[0].entity_id == "country/USA"

    def test_long_lowercase_name_unaffected(self, null_trace):
        """A lowercase input of more than 3 characters reaches the code lookup."""
        store = MockEntityStore(codes={("iso2", "de"): ["country/DEU"]})
        source = GeoExactCodeSource()
        evidence = _generate(source, store, "germany", null_trace)
        assert evidence == []


def test_local_parent_and_type_allow_short_names_only(null_trace):
    from resolvekit._packs.geo.sources.exact_name import GeoExactNameSource

    store = MockEntityStore(
        names={"ndu": ["place/1"], "na": ["place/2"]},
        codes={("iso3", "ndu"): ["country/NDU"]},
    )
    source = GeoExactNameSource()
    scoped = ResolutionContext(entity_types=["geo.admin5"], parent_ids=["place/parent"])
    assert not _generate(source, store, "Ndu", null_trace)
    assert not _generate(source, store, "Na", null_trace, context=scoped)
    assert not _generate(GeoExactCodeSource(), store, "Ndu", null_trace, context=scoped)
    assert [
        v.entity_id for v in _generate(source, store, "Ndu", null_trace, context=scoped)
    ] == ["place/1"]
