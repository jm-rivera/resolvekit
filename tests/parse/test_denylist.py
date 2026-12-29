"""Tests for the deny-list gate.

"and" is not in the deny-list. Matching is casefolded, so listing it would also
drop "AND", Andorra's alpha-3 code. The case channel drops the conjunction with
``reason="code_case_mismatch"``.
"""

from __future__ import annotations

import importlib.resources
import json

from resolvekit.core.util.sentinel import DEFAULT_BLOCKLIST


def test_common_stopwords_are_denied() -> None:
    from resolvekit.core.parse.denylist import is_denied

    assert is_denied("of")
    assert is_denied("the")
    assert is_denied("or")
    assert is_denied("a")
    assert is_denied("an")
    assert is_denied("in")
    assert is_denied("on")
    assert is_denied("at")
    assert is_denied("to")
    assert is_denied("is")
    assert is_denied("as")
    assert is_denied("by")


def test_multilingual_stopwords_are_denied() -> None:
    from resolvekit.core.parse.denylist import is_denied

    assert is_denied("et")  # French/Latin "and"
    assert is_denied("y")  # Spanish "and"
    assert is_denied("und")  # German "and"
    assert is_denied("de")  # French/Spanish "of/from"
    assert is_denied("la")  # French/Spanish "the"
    assert is_denied("le")  # French "the"


def test_common_noun_place_alias_homographs_are_denied() -> None:
    """Common English nouns that collide with foreign-language place aliases are denied.

    "island" and "islands" match Iceland's Danish/German/Norwegian alias "Island"
    (country/ISL) at high score.  The bare noun must be denied so sentences
    like "a small island off Norway" do not produce a country/ISL entity.
    """
    from resolvekit.core.parse.denylist import is_denied

    assert is_denied("island")
    assert is_denied("islands")
    assert is_denied("Island")
    assert is_denied("Islands")

    # Multi-word surfaces containing "islands" are NOT denied: leftmost-longest
    # AC matching emits the full alias, not a bare "islands" token.
    assert not is_denied("Solomon Islands")
    assert not is_denied("Faroe Islands")
    assert not is_denied("Marshall Islands")


def test_entity_names_are_not_denied() -> None:
    from resolvekit.core.parse.denylist import is_denied

    assert not is_denied("chad")
    assert not is_denied("kenya")
    assert not is_denied("somalia")
    assert not is_denied("united states")


def test_iso_codes_are_not_denied() -> None:
    """ISO country codes must never appear in the deny-list.

    Matching is casefolded, so a term equal to a casefolded ISO code would also
    block the all-caps code.
    """
    from resolvekit.core.parse.denylist import is_denied

    assert not is_denied("and"), (
        "'and' must not be denied: its casefolded form matches the ISO alpha-3 "
        "code 'AND' (Andorra), which should still resolve via the case channel"
    )
    # Likewise for other codes that collide with common words
    assert not is_denied("us")  # iso2 USA
    assert not is_denied("eu")  # common org acronym
    assert not is_denied("who")  # org acronym


def test_casefold_normalization() -> None:
    from resolvekit.core.parse.denylist import is_denied

    assert is_denied("The")
    assert is_denied("THE")
    assert is_denied("tHe")

    assert is_denied("Of")
    assert is_denied("OF")


def test_deny_set_module_constant_is_frozenset() -> None:
    """_DENY_SET is a frozenset of casefolded strings loaded at import."""
    from resolvekit.core.parse.denylist import _DENY_SET

    assert isinstance(_DENY_SET, frozenset)
    assert len(_DENY_SET) > 0
    for term in _DENY_SET:
        assert term == term.casefold(), f"Term {term!r} is not casefolded"


def test_deny_list_json_ships_in_wheel() -> None:
    """The deny_list.json data file ships inside the installed package."""
    path = importlib.resources.files("resolvekit").joinpath(
        "_data/parse/deny_list.json"
    )
    assert path.is_file(), (
        "_data/parse/deny_list.json is not accessible via importlib.resources — "
        "check wheel-exclude rules in pyproject.toml"
    )

    content = json.loads(path.read_text(encoding="utf-8"))  # type: ignore[attr-defined]
    assert "version" in content
    assert "terms" in content
    assert isinstance(content["terms"], list)
    assert len(content["terms"]) > 0


def test_all_caps_forms_bypass_deny_gate() -> None:
    """All-caps ASCII surfaces skip the deny-list and reach the code channel.

    'LA' and 'IN' are wanted codes, while 'la' and 'in' are deny-listed. Only the
    gate in link_span is case-aware. is_denied() ignores case.
    """
    from resolvekit.core.parse.automaton import _RawHit
    from resolvekit.core.parse.denylist import is_denied
    from resolvekit.core.parse.result import DroppedSpan
    from tests.parse.linking import link_span

    assert is_denied("la")
    assert is_denied("La")
    assert is_denied("LA")
    assert is_denied("in")
    assert is_denied("In")
    assert is_denied("IN")

    class _StubBackend:
        """Always returns NO_MATCH, so the drop reason shows which gate fired."""

        _sentinel_blocklist = DEFAULT_BLOCKLIST

        def _resolve_one(self, text, *, context=None):
            from resolvekit.core.model.result import (
                ResolutionResult,
                ResolutionStatus,
            )

            return ResolutionResult(
                status=ResolutionStatus.NO_MATCH,
                score=None,
                candidates=[],
                reasons=[],
                query_text=text,
            )

        @property
        def pack_normalizers(self):
            return {}

        @property
        def available_packs(self):
            return frozenset({"geo"})

        def store_for(self, pack_id):
            raise ValueError(pack_id)

        def data_version_summary(self):
            return ""

    stub = _StubBackend()

    for lower_surface in ("la", "La"):
        hit = _RawHit(
            start=0,
            end=len(lower_surface),
            surface=lower_surface,
            entity_ids=[],
            pack_id="geo",
            code_shaped=False,
        )
        outcome = link_span(
            hit,
            backend=stub,
            base_context=None,
            min_score=None,
            ctx_cache={},
            include_nil=True,
        )
        assert isinstance(outcome, DroppedSpan) and outcome.reason == "deny_list", (
            f"Expected deny_list drop for {lower_surface!r}, got {outcome!r}"
        )

    # "LA" and "IN" pass the deny-list gate
    for caps_surface in ("LA", "IN"):
        hit = _RawHit(
            start=0,
            end=len(caps_surface),
            surface=caps_surface,
            entity_ids=[],
            pack_id="geo",
            code_shaped=False,
        )
        outcome = link_span(
            hit,
            backend=stub,
            base_context=None,
            min_score=None,
            ctx_cache={},
            include_nil=True,
        )
        assert not (
            isinstance(outcome, DroppedSpan) and outcome.reason == "deny_list"
        ), (
            f"All-caps {caps_surface!r} must NOT be dropped by deny_list gate; "
            f"got {outcome!r}"
        )

    for lower_surface in ("in", "In"):
        hit = _RawHit(
            start=0,
            end=len(lower_surface),
            surface=lower_surface,
            entity_ids=[],
            pack_id="geo",
            code_shaped=False,
        )
        outcome = link_span(
            hit,
            backend=stub,
            base_context=None,
            min_score=None,
            ctx_cache={},
            include_nil=True,
        )
        assert isinstance(outcome, DroppedSpan) and outcome.reason == "deny_list", (
            f"Expected deny_list drop for {lower_surface!r}, got {outcome!r}"
        )


def test_deny_list_gate_fires_in_parse_pipeline(parse_geo_resolver) -> None:
    """A deny-listed surface is dropped before resolution.

    The hit goes straight into link_span, so the test does not depend on the
    automaton detecting "of".
    """
    from resolvekit.core.parse.automaton import _RawHit
    from resolvekit.core.parse.result import DroppedSpan
    from tests.parse.linking import link_span

    class _Adapter:
        _sentinel_blocklist = DEFAULT_BLOCKLIST

        def __init__(self, resolver) -> None:
            self._resolver = resolver

        def _resolve_one(self, text, *, context=None):
            import weakref

            from resolvekit.core.explain.protocol import Explainer

            resolver_as_explainer: Explainer = self._resolver  # type: ignore[assignment]
            ref = weakref.ref(resolver_as_explainer)
            return self._resolver._resolve_inner(
                text,
                normalized_domain=None,
                context=context,
                include_entity=False,
                timeout=None,
                _self_ref=ref,
            )

        @property
        def pack_normalizers(self):
            return self._resolver._pack_normalizers

        @property
        def available_packs(self):
            return self._resolver._runner.available_packs

        def store_for(self, pack_id):
            return self._resolver.store_for_domain(pack_id)

        def data_version_summary(self):
            return self._resolver._summary_data_version() or ""

    adapter = _Adapter(parse_geo_resolver)

    hit = _RawHit(
        start=10,
        end=12,
        surface="of",
        entity_ids=["country/KEN"],  # as if the automaton had matched it
        pack_id="geo",
    )

    outcome = link_span(
        hit,
        backend=adapter,
        base_context=None,
        min_score=None,
        ctx_cache={},
        include_nil=True,
    )

    assert isinstance(outcome, DroppedSpan), (
        f"Expected DroppedSpan for 'of', got: {outcome!r}"
    )
    assert outcome.reason == "deny_list", (
        f"Expected reason='deny_list', got: {outcome.reason!r}"
    )
    assert outcome.surface == "of"


def test_deny_list_gate_fires_for_the(parse_geo_resolver) -> None:
    from resolvekit.core.parse.automaton import _RawHit
    from resolvekit.core.parse.result import DroppedSpan
    from tests.parse.linking import link_span

    class _Adapter:
        _sentinel_blocklist = DEFAULT_BLOCKLIST

        def __init__(self, resolver) -> None:
            self._resolver = resolver

        def _resolve_one(self, text, *, context=None):
            import weakref

            from resolvekit.core.explain.protocol import Explainer

            resolver_as_explainer: Explainer = self._resolver  # type: ignore[assignment]
            ref = weakref.ref(resolver_as_explainer)
            return self._resolver._resolve_inner(
                text,
                normalized_domain=None,
                context=context,
                include_entity=False,
                timeout=None,
                _self_ref=ref,
            )

        @property
        def pack_normalizers(self):
            return self._resolver._pack_normalizers

        @property
        def available_packs(self):
            return self._resolver._runner.available_packs

        def store_for(self, pack_id):
            return self._resolver.store_for_domain(pack_id)

        def data_version_summary(self):
            return self._resolver._summary_data_version() or ""

    adapter = _Adapter(parse_geo_resolver)

    hit = _RawHit(
        start=0,
        end=3,
        surface="the",
        entity_ids=[],
        pack_id="geo",
    )

    outcome = link_span(
        hit,
        backend=adapter,
        base_context=None,
        min_score=None,
        ctx_cache={},
        include_nil=True,
    )

    assert isinstance(outcome, DroppedSpan)
    assert outcome.reason == "deny_list"


def test_entity_names_pass_deny_gate(parse_geo_resolver) -> None:
    from resolvekit.core.parse.automaton import _RawHit
    from resolvekit.core.parse.result import DroppedSpan
    from tests.parse.linking import link_span

    class _Adapter:
        _sentinel_blocklist = DEFAULT_BLOCKLIST

        def __init__(self, resolver) -> None:
            self._resolver = resolver

        def _resolve_one(self, text, *, context=None):
            import weakref

            from resolvekit.core.explain.protocol import Explainer

            resolver_as_explainer: Explainer = self._resolver  # type: ignore[assignment]
            ref = weakref.ref(resolver_as_explainer)
            return self._resolver._resolve_inner(
                text,
                normalized_domain=None,
                context=context,
                include_entity=False,
                timeout=None,
                _self_ref=ref,
            )

        @property
        def pack_normalizers(self):
            return self._resolver._pack_normalizers

        @property
        def available_packs(self):
            return self._resolver._runner.available_packs

        def store_for(self, pack_id):
            return self._resolver.store_for_domain(pack_id)

        def data_version_summary(self):
            return self._resolver._summary_data_version() or ""

    adapter = _Adapter(parse_geo_resolver)

    for surface, entity_ids in [
        ("Kenya", ["country/KEN"]),
        ("Somalia", ["country/SOM"]),
    ]:
        hit = _RawHit(
            start=0,
            end=len(surface),
            surface=surface,
            entity_ids=entity_ids,
            pack_id="geo",
        )
        outcome = link_span(
            hit,
            backend=adapter,
            base_context=None,
            min_score=None,
            ctx_cache={},
            include_nil=True,
        )
        assert not (
            isinstance(outcome, DroppedSpan) and outcome.reason == "deny_list"
        ), f"Entity name {surface!r} was incorrectly denied: {outcome!r}"
