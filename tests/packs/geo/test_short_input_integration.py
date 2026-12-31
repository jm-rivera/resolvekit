"""Integration tests for the short-input gate across all geo sources.

They run the full Resolver pipeline, so a degenerate input cannot reach a match
through any source.
"""

import pytest

from resolvekit import Resolver
from resolvekit._core.model import ResolutionContext


@pytest.fixture(scope="module")
def resolver() -> Resolver:
    return Resolver.auto()


# (query, why it must not resolve)
_BAD_INPUTS = [
    ("A", "single-letter ITU code"),
    ("i", "lowercase single letter"),
    ("I", "uppercase single letter"),
    ("F", "uppercase single letter"),
    ("NA", "ISO2 for Namibia, but universal missing-value sentinel"),
    ("Na", "casing variant of NA"),
    ("na", "lowercase NA"),
    ("NULL", "spreadsheet null marker"),
    ("null", "lowercase null"),
    ("N/A", "missing-value marker"),
    ("n/a", "lowercase missing-value marker"),
    ("#N/A", "Excel error code"),
    ("NaN", "numeric NaN marker"),
    ("nan", "lowercase NaN"),
    ("TBD", "to-be-determined"),
    ("--", "punctuation-only sentinel"),
    # Lowercase ISO codes are also common English/data stopwords and must not
    # silently resolve at high score without an explicit geo hint.
    ("us", "common English word and ISO2 for USA"),
    ("in", "common English preposition and ISO2 for India"),
    ("is", "common English verb and ISO2 for Iceland"),
    ("it", "common English pronoun and ISO2 for Italy"),
    ("to", "common English preposition and ISO2 for Tonga"),
    ("as", "common English word and ISO2 for American Samoa"),
    ("by", "common English preposition and ISO2 for Belarus"),
    ("no", "common English word and ISO2 for Norway"),
    ("be", "common English verb and ISO2 for Belgium"),
    ("at", "common English preposition and ISO2 for Austria"),
    ("do", "common English verb and ISO2 for Dominican Republic"),
    ("my", "common English word and ISO2 for Malaysia"),
    ("id", "common English word and ISO2 for Indonesia"),
    ("me", "common English pronoun and ISO2 for Montenegro"),
    ("so", "common English word and ISO2 for Somalia"),
    ("am", "common English verb and ISO2 for Armenia"),
    ("re", "common English word and ISO2 for Réunion"),
    ("ad", "common English word and ISO2 for Andorra"),
    ("gb", "lowercase ISO2 — blocked without hint"),
    ("fra", "lowercase ISO3 — blocked without hint"),
    ("usa", "lowercase ISO3 — blocked without hint"),
    ("gbr", "lowercase ISO3 — blocked without hint"),
    ("ita", "lowercase ISO3 — blocked without hint"),
]


# These resolve without a hint. Lowercase ISO codes need a geo entity_type hint,
# see TestContextHintBehavior.
_GOOD_INPUTS = [
    ("US", "country/USA"),
    ("GB", "country/GBR"),
    ("IT", "country/ITA"),
    ("IN", "country/IND"),
    ("NO", "country/NOR"),
    ("USA", "country/USA"),
    ("GBR", "country/GBR"),
    ("ITA", "country/ITA"),
    ("Italy", "country/ITA"),
    ("United States", "country/USA"),
    ("United Kingdom", "country/GBR"),
]


@pytest.mark.parametrize("query,reason", _BAD_INPUTS)
def test_bad_inputs_return_no_match(resolver, query, reason):
    result = resolver.resolve(query)
    assert result.status.value == "no_match", (
        f"{query!r} ({reason}) silently resolved to "
        f"{result.candidates[0].entity_id if result.candidates else None} "
        f"with score {result.score}"
    )


@pytest.mark.parametrize("query", ["us", "i", "#N/A"])
def test_explain_says_that_the_gate_stopped_each_source(resolver, query):
    reasons = {
        event["source"]: event["data"].get("reason")
        for event in resolver.resolve(query).explain(verbosity="full").trace_events
        if event["event_type"] == "candidates_generated"
    }
    for source in (
        "geo_exact_code",
        "geo_exact_name",
        "geo_folded_exact_name",
        "geo_fts",
        "geo_symspell",
        "geo_fuzzy_retrieval",
    ):
        assert reasons[source] == "short_input", source


def test_explain_says_that_a_code_needs_capitals(resolver):
    assert "'USA'" in str(resolver.resolve("usa").explain().applied_rules)
    # No code or short name has this text.
    assert resolver.resolve("zzq").explain().applied_rules == []


@pytest.mark.parametrize("query,expected", _GOOD_INPUTS)
def test_good_inputs_still_resolve(resolver, query, expected):
    result = resolver.resolve(query)
    assert result.status.value == "resolved", (
        f"{query!r} regressed to {result.status.value}"
    )
    assert result.candidates[0].entity_id == expected


class TestContextHintBehavior:
    @pytest.fixture
    def country_ctx(self) -> ResolutionContext:
        return ResolutionContext(entity_types=frozenset({"geo.country"}))

    @pytest.mark.parametrize(
        "query,expected",
        [
            ("us", "country/USA"),
            ("in", "country/IND"),
            ("no", "country/NOR"),
            # A hint admits uppercase single letters, the ITU/UIC casing.
            ("A", "country/AUT"),
            ("I", "country/ITA"),
            ("F", "country/FRA"),
            # Capitals resolve with or without a hint.
            ("US", "country/USA"),
            # "chad" has 4 characters, above the short-alpha limit of 3, so the
            # name source resolves it.
            ("chad", "country/TCD"),
        ],
    )
    def test_short_alpha_resolves_with_country_context(
        self, resolver, country_ctx, query, expected
    ):
        result = resolver.resolve(query, context=country_ctx)
        assert result.status.value == "resolved", (
            f"{query!r} did not resolve with a geo hint (expected {expected!r})"
        )
        assert result.candidates[0].entity_id == expected

    @pytest.mark.parametrize(
        "query", ["NA", "NULL", "N/A", "#N/A", "NaN", "TBD", "--", "nan"]
    )
    def test_degenerate_tokens_blocked_even_with_context(
        self, resolver, country_ctx, query
    ):
        result = resolver.resolve(query, context=country_ctx)
        assert result.status.value == "no_match", (
            f"{query!r} resolved despite being a degenerate sentinel"
        )

    @pytest.mark.parametrize(
        "query",
        [
            "i",
            "a",
        ],
    )
    def test_single_lowercase_letter_blocked_even_with_hint(
        self, resolver, country_ctx, query
    ):
        """A geo hint does not admit a single lowercase letter.

        Uppercase "I" and "A" follow the ITU/UIC casing and are admitted.
        """
        result = resolver.resolve(query, context=country_ctx)
        assert result.status.value == "no_match", (
            f"{query!r} resolved despite being a single lowercase letter with a hint"
        )
