"""Tests for Resolver facade."""

import pytest

from resolvekit._core.api import Resolver
from resolvekit._core.errors import (
    AmbiguousResolutionError,
    ResolutionError,
)
from resolvekit._core.explain import NullTraceSink
from resolvekit._core.model import (
    EntityRecord,
    MatchTier,
    ReasonCode,
    ResolutionStatus,
)
from resolvekit._core.util.normalization import TextNormalizer
from tests.conftest import MockEntityStore, single_pack_runner


# Threshold 0.8 and an inclusive 0.1 gap.
def test_resolver_normalizes_and_resolves():
    store = MockEntityStore(codes={("iso2", "us"): ["country/USA"]})

    runner = single_pack_runner(
        trace_sink=NullTraceSink(),
        store=store,
    )

    resolver = Resolver(runner=runner, normalizer=TextNormalizer())
    result = resolver.resolve("US")

    assert result.status == ResolutionStatus.RESOLVED
    assert result.pack_id == "test"
    assert result.match_tier == MatchTier.EXACT_CODE


def test_resolved_result_includes_pack_and_match_tier():
    store = MockEntityStore(
        entities={
            "country/USA": EntityRecord(
                entity_id="country/USA",
                entity_type="geo.country",
                canonical_name="United States",
                canonical_name_norm="united states",
            )
        },
        codes={("iso2", "us"): ["country/USA"]},
    )

    runner = single_pack_runner(
        trace_sink=NullTraceSink(),
        store=store,
        pack_id="geo",
    )

    resolver = Resolver(runner=runner, normalizer=TextNormalizer())
    result = resolver.resolve("US")

    assert result.status == ResolutionStatus.RESOLVED
    assert result.pack_id == "geo"
    assert result.match_tier == MatchTier.EXACT_CODE


def test_blank_query_returns_explicit_no_match():
    store = MockEntityStore(codes={("iso2", "us"): ["country/USA"]})

    runner = single_pack_runner(
        trace_sink=NullTraceSink(),
        store=store,
    )

    resolver = Resolver(runner=runner, normalizer=TextNormalizer())
    result = resolver.resolve("   ")

    assert result.status == ResolutionStatus.NO_MATCH
    assert result.reasons == (ReasonCode.INVALID_QUERY,)


def test_blank_query_with_explanation_returns_scorecard():
    store = MockEntityStore(codes={("iso2", "us"): ["country/USA"]})

    runner = single_pack_runner(
        trace_sink=NullTraceSink(),
        store=store,
    )

    resolver = Resolver(runner=runner, normalizer=TextNormalizer())
    result = resolver.resolve("   ")
    scorecard = result.explain()

    assert result.status == ResolutionStatus.NO_MATCH
    assert result.reasons == (ReasonCode.INVALID_QUERY,)
    assert scorecard.status == ResolutionStatus.NO_MATCH
    assert scorecard.normalized_text == ""


def _places(**names: str) -> Resolver:
    store = MockEntityStore(
        entities={
            f"city/{key}": EntityRecord(
                entity_id=f"city/{key}",
                entity_type="geo.city",
                canonical_name=name,
                canonical_name_norm=name.lower(),
            )
            for key, name in names.items()
        }
    )
    runner = single_pack_runner(
        store=store, pack_id="geo", type_prefixes=frozenset({"geo"})
    )
    return Resolver(runner=runner, normalizer=TextNormalizer())


def test_ambiguous_results_include_display_metadata():
    result = _places(Paris_FR="Paris", Paris_TX="Paris").resolve("Paris")

    assert result.status == ResolutionStatus.AMBIGUOUS
    assert result.pack_id == "geo"
    assert result.match_tier == MatchTier.EXACT_NAME
    for candidate in result.candidates:
        assert candidate.canonical_name == "Paris"
        assert candidate.entity_type == "geo.city"
        assert candidate.pack_id == "geo"


def test_no_match_lists_the_closest_names():
    result = _places(a="Springfield Gardens", b="Rome").resolve("Springfield Lakes")

    assert result.status == ResolutionStatus.NO_MATCH
    assert result.reasons == (ReasonCode.PARTIAL_NAME,)
    assert [candidate.entity_id for candidate in result.candidates] == ["city/a"]


class TestResolverFromDatapacks:
    def test_resolve_simple(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])

        result = resolver.resolve("US")

        assert result.status == ResolutionStatus.RESOLVED
        assert result.entity_id == "country/USA"

    def test_resolve_with_context(self, geo_test_datapack):
        from datetime import date

        from resolvekit._core.model import ResolutionContext

        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])

        result = resolver.resolve(
            "United States",
            context=ResolutionContext(as_of=date(2024, 1, 1)),
        )

        assert result.status == ResolutionStatus.RESOLVED

    @pytest.mark.parametrize(
        "query",
        [
            "US",  # exact code
            "Untied States",  # typo
            "qzwxz-no-match-here",  # no match
        ],
    )
    def test_explain_with_full_verbosity_does_not_crash(self, geo_test_datapack, query):
        from resolvekit._core.explain import Verbosity

        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])

        timing = resolver.resolve(query).explain(verbosity=Verbosity.FULL).timing
        assert timing is not None
        assert timing.total_ms is not None
        assert timing.total_ms >= 0.0

    def test_code_systems_returns_store_systems(self, geo_test_datapack):
        """code_systems() must reflect real code systems in the loaded stores."""
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])

        systems = resolver.code_systems()

        assert "iso2" in systems

    def test_resolver_uses_custom_normalizer(self, geo_test_datapack):
        calls = []

        class TracingNormalizer(TextNormalizer):
            def normalize(self, text: str):
                calls.append(text)
                return super().normalize(text)

        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack],
            normalizer=TracingNormalizer(),
        )

        resolver.resolve("United States")

        assert "United States" in calls

    def test_default_normalization_is_casefold(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])

        normalized = resolver._normalize("UNITED STATES")

        assert normalized.normalized == "united states"

    def test_raises_without_a_datapack(self):
        with pytest.raises(ValueError, match="No valid packs found"):
            Resolver.from_datapacks(datapack_paths=[])

    def test_domain_is_accepted(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack],
        )

        result = resolver.resolve("US", domain="geo")

        assert result.status == ResolutionStatus.RESOLVED
        assert result.explain().entity_id == result.entity_id

    def test_query_length_guardrail_applied_to_raw_text(self, geo_test_datapack):
        from resolvekit._core.explain import Verbosity

        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack],
            max_query_length=10,
        )

        result = resolver.resolve("United States of America is a country")
        scorecard = result.explain(verbosity=Verbosity.MINIMAL)

        assert len(scorecard.query_text) == 10
        assert scorecard.query_text == "United Sta"


class TestResolverIntrospection:
    def test_domains_property(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        assert resolver.domains == ["geo"]

    def test_info_returns_resolver_info(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        info = resolver.info
        assert "geo" in info.domains
        assert info.max_query_length is not None
        assert info.closed is False

    def test_info_after_close(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        resolver.close()
        assert resolver.info.closed is True

    def test_info_includes_version_metadata(self, geo_test_datapack):
        """info must surface data_version, data_versions, resolvekit_version."""
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        info = resolver.info
        assert info.data_versions is not None
        assert info.resolvekit_version
        # Test fixture doesn't set data_version, so it falls back to datapack_id
        assert info.data_version == "geo_test_v1"
        assert info.data_versions == {
            "geo": {
                "geo.countries": {
                    "datapack_id": "geo_test_v1",
                    "data_version": None,
                    "build_timestamp": "2024-01-15T10:00:00Z",
                }
            }
        }

    def test_repr_open(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        r = repr(resolver)
        assert "geo" in r
        assert "open" in r

    def test_repr_closed(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        resolver.close()
        assert "closed" in repr(resolver)


class TestResolutionResultRepr:
    def test_resolved_repr(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        result = resolver.resolve("US")
        r = repr(result)
        assert "resolved" in r
        assert "country/USA" in r

    def test_no_match_repr(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        result = resolver.resolve("   ")
        r = repr(result)
        assert "no_match" in r

    def test_resolved_repr_html(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        result = resolver.resolve("US")
        html = result._repr_html_()
        assert "<table" in html
        assert "resolved" in html
        assert "country/USA" in html

    def test_no_match_repr_html(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        result = resolver.resolve("   ")
        html = result._repr_html_()
        assert "<table" in html
        assert "no_match" in html


class TestScorecardRepr:
    def test_scorecard_repr(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        r = repr(resolver.resolve("US").explain())
        assert "Scorecard" in r
        assert "resolved" in r

    def test_scorecard_repr_html(self, geo_test_datapack):
        resolver = Resolver.from_datapacks(datapack_paths=[geo_test_datapack])
        html = resolver.resolve("US").explain()._repr_html_()
        assert "<table" in html
        assert "resolved" in html


class TestGetEntity:
    def test_get_entity_returns_record(self):
        store = MockEntityStore(
            entities={
                "country/USA": EntityRecord(
                    entity_id="country/USA",
                    entity_type="geo.country",
                    canonical_name="United States",
                    canonical_name_norm="united states",
                )
            },
        )
        runner = single_pack_runner(
            trace_sink=NullTraceSink(),
            store=store,
        )
        resolver = Resolver(runner=runner)

        entity = resolver.entity("country/USA")

        assert entity is not None
        assert entity.entity_id == "country/USA"
        assert entity.canonical_name == "United States"

    def test_get_entity_not_found(self):
        store = MockEntityStore()
        runner = single_pack_runner(
            trace_sink=NullTraceSink(),
            store=store,
        )
        resolver = Resolver(runner=runner)

        assert resolver.entity("country/UNKNOWN") is None

    def test_get_entity_closed_raises(self):
        import pytest

        store = MockEntityStore()
        runner = single_pack_runner(
            trace_sink=NullTraceSink(),
            store=store,
        )
        resolver = Resolver(runner=runner)
        resolver.close()

        with pytest.raises(RuntimeError, match="closed"):
            resolver.entity("country/USA")


def _make_simple_resolver() -> Resolver:
    store = MockEntityStore(codes={("iso2", "us"): ["country/USA"]})
    runner = single_pack_runner(
        trace_sink=NullTraceSink(),
        store=store,
    )
    return Resolver(runner=runner, normalizer=TextNormalizer())


class TestEmptyInputGuard:
    def test_resolve_none_returns_no_match(self):
        resolver = _make_simple_resolver()
        result = resolver.resolve(None)  # type: ignore[arg-type]
        assert result.status == ResolutionStatus.NO_MATCH
        assert result.reasons == (ReasonCode.INVALID_QUERY,)

    def test_resolve_empty_string_returns_no_match(self):
        resolver = _make_simple_resolver()
        result = resolver.resolve("")
        assert result.status == ResolutionStatus.NO_MATCH
        assert result.reasons == (ReasonCode.INVALID_QUERY,)

    def test_resolve_whitespace_returns_no_match(self):
        resolver = _make_simple_resolver()
        result = resolver.resolve("   \t\n")
        assert result.status == ResolutionStatus.NO_MATCH
        assert result.reasons == (ReasonCode.INVALID_QUERY,)

    @pytest.mark.parametrize("value", [None, ""])
    def test_text_that_cannot_match_is_explained(self, value):
        resolver = _make_simple_resolver()
        card = resolver.resolve(value).explain()
        assert card.status == ResolutionStatus.NO_MATCH
        assert tuple(card.reasons) == (ReasonCode.INVALID_QUERY,)

    @pytest.mark.parametrize("value", [float("nan"), 840, 3.14])
    def test_resolve_numeric_coerces_to_no_match(self, value):
        """int / float / NaN are coerced to string and resolved (not INVALID_INPUT_TYPE)."""
        resolver = _make_simple_resolver()
        result = resolver.resolve(value)  # type: ignore[arg-type]
        assert result.status == ResolutionStatus.NO_MATCH
        assert ReasonCode.INVALID_INPUT_TYPE not in result.reasons

    @pytest.mark.parametrize("value", [b"United States", [], {}, object()])
    def test_resolve_unsupported_types_raise(self, value):
        resolver = _make_simple_resolver()
        with pytest.raises(TypeError):
            resolver.resolve(value)  # type: ignore[arg-type]

    @pytest.mark.parametrize("value", [float("nan"), 840])
    def test_resolve_id_numeric_coerces_to_none(self, value):
        """int and float become strings, which the mock store does not match."""
        resolver = _make_simple_resolver()
        assert resolver.resolve_id(value) is None  # type: ignore[arg-type]

    def test_resolve_id_bytes_raises(self):
        resolver = _make_simple_resolver()
        with pytest.raises(TypeError):
            resolver.resolve_id(b"X")  # type: ignore[arg-type]


class TestResolveIdErrorRaise:
    def test_resolve_id_raises_on_error_status(self):
        from typing import ClassVar

        from resolvekit._core.model import ResolutionResult

        class ErrorRunner:
            available_packs: ClassVar[list] = []

            def resolve(self, query, context, **kwargs):
                return ResolutionResult(status=ResolutionStatus.ERROR)

            def get_entity(self, entity_id):
                return None

            def lookup_code(self, system, value):
                return []

            def close(self):
                pass

        resolver = Resolver(runner=ErrorRunner())  # type: ignore[arg-type]
        with pytest.raises(ResolutionError) as exc_info:
            resolver.resolve_id("anything")
        assert exc_info.value.status == ResolutionStatus.ERROR

    def test_resolve_id_returns_none_for_no_match(self):
        resolver = _make_simple_resolver()
        result = resolver.resolve_id("unknown entity xyz")
        assert result is None

    def test_resolve_id_raises_ambiguous(self):
        with pytest.raises(AmbiguousResolutionError):
            _places(FR="Paris", TX="Paris").resolve_id("Paris")


class TestUnknownCodeSystemExported:
    def test_unknown_code_system_exported_from_errors_submodule(self):
        from resolvekit.errors import UnknownCodeSystemError

        assert UnknownCodeSystemError is not None


class TestExplicitKwargs:
    def test_auto_rejects_unknown_kwarg(self):
        with pytest.raises(TypeError):
            Resolver.auto(typo_param=True)  # type: ignore[call-arg]

    def test_from_modules_rejects_unknown_kwarg(self):
        with pytest.raises(TypeError):
            Resolver.from_modules(module_ids=[], typo_param=True)  # type: ignore[call-arg]

    def test_from_datapacks_rejects_unknown_kwarg(self):
        with pytest.raises(TypeError):
            Resolver.from_datapacks(datapack_paths=["/tmp/none"], typo_param=True)  # type: ignore[call-arg]


class TestExplainedResolutionRepr:
    def test_repr_contains_status_and_entity(self, geo_test_datapack):

        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack],
        )
        explained = resolver._resolve_explained("US")
        r = repr(explained)
        assert "ExplainedResolution" in r
        assert "resolved" in r
        assert "country/USA" in r

    def test_repr_no_match(self, geo_test_datapack):

        resolver = Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack],
        )
        explained = resolver._resolve_explained("xyzzy_no_entity")
        r = repr(explained)
        assert "ExplainedResolution" in r
        assert "no_match" in r or "(no match)" in r


class TestTimeoutParam:
    def test_resolve_rejects_nonpositive_timeout(self):
        resolver = _make_simple_resolver()
        with pytest.raises(
            ValueError, match="timeout must be a positive finite number"
        ):
            resolver.resolve("US", timeout=0)

    def test_resolve_rejects_negative_timeout(self):
        resolver = _make_simple_resolver()
        with pytest.raises(
            ValueError, match="timeout must be a positive finite number"
        ):
            resolver.resolve("US", timeout=-1.0)

    def test_resolve_accepts_positive_timeout(self):
        resolver = _make_simple_resolver()
        result = resolver.resolve("US", timeout=5.0)
        assert result.status == ResolutionStatus.RESOLVED
