"""Tests for PackAutomaton, the entity detector of parse().

All tests use bundled SMALL geo data (countries only) or hand-built
SQLite fixtures. LARGE/city data is remote — tests must remain CI-safe
and offline-safe.
"""

from __future__ import annotations

import sqlite3
import time
import tracemalloc
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from resolvekit._core.datapack import NORMALIZER_VERSION
from resolvekit._core.parse.automaton import PackAutomaton
from resolvekit._core.parse.offsets import normalize_aligned
from resolvekit._core.store.interface import EntityStore
from resolvekit._core.store.sqlite import SQLiteEntityStore
from resolvekit._core.util.normalization import NormalizationProfile
from resolvekit._packs.geo.pack import GEO_NORMALIZATION_PROFILE
from resolvekit._packs.org.pack import ORG_NORMALIZATION_PROFILE


@pytest.fixture
def countries_automaton(countries_store: SQLiteEntityStore) -> PackAutomaton:
    """Build a SMALL geo automaton over the bundled countries data."""
    from resolvekit._packs._places import _SMALL_ENTITY_TYPE_PREFIXES

    return PackAutomaton(
        store=countries_store,
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_prefixes=_SMALL_ENTITY_TYPE_PREFIXES,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_synthetic_store(tmp_path: Path) -> SQLiteEntityStore:
    """Build a minimal store with a multi-id collision ("georgia") and an org.

    Entities:
      country/KEN  geo.country  Kenya
      country/GEO  geo.country  Georgia  ← collides with admin1/GEO-TB
      admin1/GEO-TB  geo.admin1  Georgia  ← same surface
      admin1/KEN-001  geo.admin1  Nairobi County
    """
    db_path = tmp_path / "entities.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE entities (
            entity_id TEXT PRIMARY KEY,
            entity_type TEXT NOT NULL,
            canonical_name TEXT NOT NULL,
            canonical_name_norm TEXT NOT NULL,
            valid_from TEXT,
            valid_until TEXT
        );
        CREATE TABLE names (
            entity_id TEXT NOT NULL,
            name_kind TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            lang TEXT,
            script TEXT,
            is_preferred INTEGER DEFAULT 0
        );
        CREATE TABLE codes (
            entity_id TEXT NOT NULL,
            system TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            PRIMARY KEY (entity_id, system)
        );
        CREATE TABLE relations (
            entity_id TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            target_id TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);

        INSERT INTO entities VALUES
            ('country/KEN', 'geo.country', 'Kenya', 'kenya', NULL, NULL),
            ('country/GEO', 'geo.country', 'Georgia', 'georgia', NULL, NULL),
            ('admin1/GEO-TB', 'geo.admin1', 'Georgia', 'georgia', NULL, NULL),
            ('admin1/KEN-001', 'geo.admin1', 'Nairobi County', 'nairobi county', NULL, NULL);

        INSERT INTO names VALUES
            ('country/KEN', 'canonical', 'Kenya', 'kenya', 'en', NULL, 1),
            ('country/GEO', 'canonical', 'Georgia', 'georgia', 'en', NULL, 1),
            ('admin1/GEO-TB', 'canonical', 'Georgia', 'georgia', 'en', NULL, 1),
            ('admin1/KEN-001', 'canonical', 'Nairobi County', 'nairobi county', 'en', NULL, 1);
        """
    )
    conn.commit()
    conn.close()
    return SQLiteEntityStore(db_path)


def _build_org_store(tmp_path: Path) -> SQLiteEntityStore:
    """Build a minimal org store with punctuation in surface forms."""
    db_path = tmp_path / "orgs.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE entities (
            entity_id TEXT PRIMARY KEY,
            entity_type TEXT NOT NULL,
            canonical_name TEXT NOT NULL,
            canonical_name_norm TEXT NOT NULL,
            valid_from TEXT,
            valid_until TEXT
        );
        CREATE TABLE names (
            entity_id TEXT NOT NULL,
            name_kind TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            lang TEXT,
            script TEXT,
            is_preferred INTEGER DEFAULT 0
        );
        CREATE TABLE codes (
            entity_id TEXT NOT NULL,
            system TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            PRIMARY KEY (entity_id, system)
        );
        CREATE TABLE relations (
            entity_id TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            target_id TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);

        INSERT INTO entities VALUES
            ('org/ATT', 'org.company', 'AT&T', 'att', NULL, NULL),
            ('org/UN', 'org.igo', 'United Nations', 'united nations', NULL, NULL);

        INSERT INTO names VALUES
            ('org/ATT', 'canonical', 'AT&T', 'att', 'en', NULL, 1),
            ('org/UN', 'canonical', 'United Nations', 'united nations', 'en', NULL, 1);
        """
    )
    conn.commit()
    conn.close()
    return SQLiteEntityStore(db_path)


# ---------------------------------------------------------------------------
# Basic detection with correct raw offsets
# ---------------------------------------------------------------------------


def test_basic_detection_kenya_somalia(
    countries_automaton: PackAutomaton,
) -> None:
    """find() returns hits for Kenya and Somalia with correct raw offsets."""
    raw = "drought in Kenya and Somalia"
    hits = countries_automaton.find(raw)

    # Collect by surface.
    by_surface = {h.surface: h for h in hits}
    assert "Kenya" in by_surface, f"Kenya not found in {list(by_surface)}"
    assert "Somalia" in by_surface, f"Somalia not found in {list(by_surface)}"

    kenya_hit = by_surface["Kenya"]
    somalia_hit = by_surface["Somalia"]

    # Raw offsets must recover the exact surface.
    assert raw[kenya_hit.start : kenya_hit.end] == "Kenya"
    assert raw[somalia_hit.start : somalia_hit.end] == "Somalia"

    # Entity IDs must be non-empty.
    assert kenya_hit.entity_ids
    assert somalia_hit.entity_ids

    # Pack ID propagated.
    assert kenya_hit.pack_id == "geo"
    assert somalia_hit.pack_id == "geo"


# ---------------------------------------------------------------------------
# Word-boundary rejection
# ---------------------------------------------------------------------------


def test_word_boundary_oman_in_romania(
    countries_automaton: PackAutomaton,
) -> None:
    """'Oman' must NOT be detected inside 'Romania'."""
    hits = countries_automaton.find("Romania is a country")
    surfaces = [h.surface for h in hits]
    assert "Oman" not in surfaces, f"Oman should not match inside Romania: {surfaces}"


def test_word_boundary_us_in_campus(
    countries_automaton: PackAutomaton,
) -> None:
    """'US' must NOT be detected inside 'campus'."""
    hits = countries_automaton.find("on campus")
    surfaces = [h.surface for h in hits]
    # 'us' (or 'US') should not appear since it's glued to 'camp'.
    assert not any(s.lower() == "us" for s in surfaces), (
        f"'us' should not match inside 'campus': {surfaces}"
    )


def test_word_boundary_mali_in_malice(
    countries_automaton: PackAutomaton,
) -> None:
    """'Mali' must NOT be detected inside 'Malice'."""
    hits = countries_automaton.find("Malice aforethought")
    surfaces = [h.surface for h in hits]
    assert not any(s.lower() == "mali" for s in surfaces), (
        f"'mali' should not match inside 'Malice': {surfaces}"
    )


def test_word_boundary_mali_standalone(
    countries_automaton: PackAutomaton,
) -> None:
    """Standalone 'Mali' DOES produce a hit."""
    hits = countries_automaton.find("Mali")
    surfaces = [h.surface.lower() for h in hits]
    assert "mali" in surfaces, f"Expected standalone 'Mali' hit, got {surfaces}"


# ---------------------------------------------------------------------------
# Many-to-one side-table (collision)
# ---------------------------------------------------------------------------


def test_side_table_many_to_one(tmp_path: Path) -> None:
    """A surface form with multiple entity_ids returns all of them."""
    store = _build_synthetic_store(tmp_path)
    try:
        automaton = PackAutomaton(
            store=store,
            profile=GEO_NORMALIZATION_PROFILE,
            pack_id="geo",
            small_prefixes=None,
        )
        hits = automaton.find("The state of Georgia")
        georgia_hits = [h for h in hits if h.surface.lower() == "georgia"]
        assert georgia_hits, "Expected a 'georgia' hit"
        # Should contain both country/GEO and admin1/GEO-TB.
        all_ids = set(georgia_hits[0].entity_ids)
        assert "country/GEO" in all_ids, f"country/GEO missing: {all_ids}"
        assert "admin1/GEO-TB" in all_ids, f"admin1/GEO-TB missing: {all_ids}"
    finally:
        store.close()


def test_owners_keep_their_order_and_duplicates() -> None:
    """Rows of one name can be far apart, repeat an entity or be non-ASCII."""
    rows = [
        ("georgia", "geo/2", "canonical", "Georgia"),
        ("kenya", "geo/\u00e9", "canonical", "Kenya"),
        ("georgia", "geo/1", "alias", "Georgia"),
        ("georgia", "geo/1", "alias", "GEORGIA"),
        ("mali", "geo/3", "canonical", "Mali"),
        ("georgia", "geo/2", "alias", "georgia"),
    ]
    automaton = PackAutomaton(
        store=cast(EntityStore, SimpleNamespace(iter_names=lambda **_: iter(rows))),
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_prefixes=None,
    )
    assert automaton.pattern_count == 3
    assert [h.entity_ids for h in automaton.find("Mali, Georgia, Kenya")] == [
        ["geo/3"],
        ["geo/2", "geo/1", "geo/1", "geo/2"],
        ["geo/\u00e9"],
    ]


def test_a_name_stored_as_typed_keeps_its_own_owners() -> None:
    rows = [
        ("o'neil", "geo/straight", "canonical", "O'Neil"),
        ("o\u2019neil", "geo/curly", "canonical", "O\u2019Neil"),
    ]
    automaton = PackAutomaton(
        store=cast(EntityStore, SimpleNamespace(iter_names=lambda **_: iter(rows))),
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_prefixes=None,
    )
    for raw, owner in (("O'Neil", "geo/straight"), ("O\u2019Neil", "geo/curly")):
        assert [hit.entity_ids for hit in automaton.find(raw)] == [[owner]]


def test_memory_for_each_name_is_bounded() -> None:
    """A loaded name, its unaccented spelling and its entity ID take 150 bytes."""
    number = 20_000

    def rows(**_: object) -> Iterator[tuple[str, str, str, str]]:
        for i in range(number):
            name = f"ville d\u00e9 {i}"
            yield name, f"geo/{i}", "canonical", name

    tracemalloc.start()
    try:
        automaton = PackAutomaton(
            store=cast(EntityStore, SimpleNamespace(iter_names=rows)),
            profile=GEO_NORMALIZATION_PROFILE,
            pack_id="geo",
            small_prefixes=None,
        )
        used, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # Each name has an unaccented spelling too.
    assert automaton.pattern_count == 2 * number
    assert used < 150 * number


def test_many_owners_of_an_accented_name_load_in_linear_time() -> None:
    """Loading a row does not read every other row of the same name."""
    number = 5_000
    rows = [
        ("\u00e9cole primaire", f"geo/{i}", "canonical", "x") for i in range(number)
    ]

    started = time.process_time()
    automaton = PackAutomaton(
        store=cast(EntityStore, SimpleNamespace(iter_names=lambda **_: iter(rows))),
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_prefixes=None,
    )
    # This takes about 0.02 seconds. Comparing every pair takes about 5.
    assert time.process_time() - started < 1

    (hit,) = automaton.find("ecole primaire")
    assert hit.entity_ids == [f"geo/{i}" for i in range(number)]


# ---------------------------------------------------------------------------
# Every name between two word boundaries
# ---------------------------------------------------------------------------


def _is_boundary(raw: str, index: int) -> bool:
    """Whether the character at *index* is missing or not part of a word."""
    if not 0 <= index < len(raw):
        return True
    while index > 0 and unicodedata.category(raw[index]) in {"Mn", "Mc"}:
        index -= 1  # A mark belongs to the character before it.
    category = unicodedata.category(raw[index])
    return category[0] not in "LN" and category != "Pc"


@pytest.mark.parametrize(
    "raw",
    [
        "Korea, South Korea and South Korean food",
        "South  Korea-South (Korea) 's-Gravenhage",
        "ß ßs sß **s**s Weiß",
        "a\u0301 a_s a\u203fs s's s",
        "**Sou**th Korea &amp; S&amp;S",
        "\U0001f1e9\U0001f1ea \ufb01 \ufb01s fi",
        "南 南韓 Ⅳ ½",
        "भारत भारतीय s\u0307 (\u0301s) \u0301s 1\ufe0f\u20e3s",
        "...",
    ],
)
def test_find_returns_every_name_between_word_boundaries(raw: str) -> None:
    """The hits equal those of a test of every span of the text, in order."""
    names = [
        *("s", "ss", "sss", "s's", "s&s", "a", "\u00e1", "fi", "fis", "-s", "'s"),
        *("weis", "weiss", "kore", "korea", "south", "south korea", "korea-south"),
        *("korea south", "south korean food", "'s-gravenhage", "s-gravenhage"),
        *("\U0001f1e9\U0001f1ea", "\U0001f1e9", "南", "南韓", "(korea)", "भारत", ""),
    ]
    rows = [(name, f"id/{name}", "canonical", name) for name in names]
    automaton = PackAutomaton(
        store=cast(EntityStore, SimpleNamespace(iter_names=lambda **_: iter(rows))),
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_prefixes=None,
    )
    # An empty name matches nothing, so it is not a pattern.
    assert automaton.pattern_count == len(names) - 1

    text, starts, ends = normalize_aligned(raw, GEO_NORMALIZATION_PROFILE)
    spans = sorted(
        (starts[ns], -ends[ne - 1], ne, ns)
        for ns in range(len(text))
        for ne in range(ns + 1, len(text) + 1)
        if text[ns:ne] in names
        and _is_boundary(raw, starts[ns] - 1)
        and _is_boundary(raw, ends[ne - 1])
    )
    assert [
        (hit.start, hit.end, hit.entity_ids)
        for hit in automaton.find(raw, overlapping=True)
    ] == [(start, -end, [f"id/{text[ns:ne]}"]) for start, end, ne, ns in spans]


# ---------------------------------------------------------------------------
# Offset through normalization
# ---------------------------------------------------------------------------


def test_offset_through_normalization_markdown_html(
    countries_automaton: PackAutomaton,
) -> None:
    """Hits from markdown/HTML raw input carry raw-text offsets."""
    raw = "**Kenya** &amp; Somalia"
    hits = countries_automaton.find(raw)
    by_surface_lower = {h.surface.lower(): h for h in hits}

    # Kenya must be found and its surface must be EXACTLY "Kenya" (not "Kenya**").
    assert "kenya" in by_surface_lower, f"Kenya not detected in {raw!r}: hits={hits}"
    kenya_hit = by_surface_lower["kenya"]
    assert raw[kenya_hit.start : kenya_hit.end] == "Kenya", (
        f"Expected exact 'Kenya', got {raw[kenya_hit.start : kenya_hit.end]!r}"
    )

    # Somalia must be found with exact surface.
    assert "somalia" in by_surface_lower, (
        f"Somalia not detected in {raw!r}: hits={hits}"
    )
    somalia_hit = by_surface_lower["somalia"]
    assert raw[somalia_hit.start : somalia_hit.end] == "Somalia", (
        f"Somalia raw surface mismatch: {raw[somalia_hit.start : somalia_hit.end]!r}"
    )


# ---------------------------------------------------------------------------
# Profile honored (org punctuation stripping)
# ---------------------------------------------------------------------------


def test_profile_org_punctuation(tmp_path: Path) -> None:
    """Org profile strips punctuation so 'AT&T' matches the 'att' pattern."""
    store = _build_org_store(tmp_path)
    try:
        automaton = PackAutomaton(
            store=store,
            profile=ORG_NORMALIZATION_PROFILE,
            pack_id="org",
            small_prefixes=None,
        )
        # The store's canonical norm for AT&T is 'att'.
        # The raw input 'AT&T' normalizes to 'att' under ORG_NORMALIZATION_PROFILE,
        # so the automaton should find it.
        hits = automaton.find("AT&T signed the deal")
        entity_ids_found = {eid for h in hits for eid in h.entity_ids}
        assert "org/ATT" in entity_ids_found, (
            f"Expected org/ATT hit for 'AT&T', got {entity_ids_found}"
        )
    finally:
        store.close()


def test_profile_org_construction_uses_org_profile(tmp_path: Path) -> None:
    """PackAutomaton built with ORG_NORMALIZATION_PROFILE stores the profile."""
    store = _build_org_store(tmp_path)
    try:
        automaton = PackAutomaton(
            store=store,
            profile=ORG_NORMALIZATION_PROFILE,
            pack_id="org",
            small_prefixes=None,
        )
        assert automaton._profile is ORG_NORMALIZATION_PROFILE
        assert automaton._profile.strip_punctuation is True
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Import-guard isolation
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# code_shaped side-table
# ---------------------------------------------------------------------------


def _build_code_shaped_store(tmp_path: Path) -> SQLiteEntityStore:
    """Build a store with an all-caps alias AND a canonical name for contrast.

    Names:
      country/AND  alias      'AND'     → code-shaped (all-caps, len=3)
      country/AND  canonical  'Andorra' → NOT code-shaped
      country/KEN  canonical  'Kenya'   → NOT code-shaped (real name)
    """
    db_path = tmp_path / "code_shaped.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE entities (
            entity_id TEXT PRIMARY KEY,
            entity_type TEXT NOT NULL,
            canonical_name TEXT NOT NULL,
            canonical_name_norm TEXT NOT NULL,
            valid_from TEXT,
            valid_until TEXT
        );
        CREATE TABLE names (
            entity_id TEXT NOT NULL,
            name_kind TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            lang TEXT,
            script TEXT,
            is_preferred INTEGER DEFAULT 0
        );
        CREATE TABLE codes (
            entity_id TEXT NOT NULL,
            system TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            PRIMARY KEY (entity_id, system)
        );
        CREATE TABLE relations (
            entity_id TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            target_id TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);

        INSERT INTO entities VALUES
            ('country/AND', 'geo.country', 'Andorra', 'andorra', NULL, NULL),
            ('country/KEN', 'geo.country', 'Kenya',   'kenya',   NULL, NULL);

        INSERT INTO names VALUES
            ('country/AND', 'canonical', 'Andorra', 'andorra', 'en', NULL, 1),
            ('country/AND', 'alias',     'AND',     'and',     NULL, NULL, 0),
            ('country/KEN', 'canonical', 'Kenya',   'kenya',   'en', NULL, 1);
        """
    )
    conn.commit()
    conn.close()
    return SQLiteEntityStore(db_path)


def _build_org_code_shaped_store(tmp_path: Path) -> SQLiteEntityStore:
    """Build a minimal org store with a code-shaped alias (GAP)."""
    db_path = tmp_path / "org_code_shaped.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE entities (
            entity_id TEXT PRIMARY KEY,
            entity_type TEXT NOT NULL,
            canonical_name TEXT NOT NULL,
            canonical_name_norm TEXT NOT NULL,
            valid_from TEXT,
            valid_until TEXT
        );
        CREATE TABLE names (
            entity_id TEXT NOT NULL,
            name_kind TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            lang TEXT,
            script TEXT,
            is_preferred INTEGER DEFAULT 0
        );
        CREATE TABLE codes (
            entity_id TEXT NOT NULL,
            system TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            PRIMARY KEY (entity_id, system)
        );
        CREATE TABLE relations (
            entity_id TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            target_id TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);

        INSERT INTO entities VALUES
            ('org/gap_test', 'org.igo', 'GAP Test', 'gap test', NULL, NULL);

        INSERT INTO names VALUES
            ('org/gap_test', 'canonical', 'GAP Test', 'gap test', 'en', NULL, 1),
            ('org/gap_test', 'alias',     'GAP',      'gap',      NULL, NULL, 0);
        """
    )
    conn.commit()
    conn.close()
    return SQLiteEntityStore(db_path)


def test_code_shaped_true_for_all_caps_alias(tmp_path: Path) -> None:
    """code_shaped is True for a hit whose only pattern is an all-caps alias."""
    store = _build_code_shaped_store(tmp_path)
    try:
        automaton = PackAutomaton(
            store=store,
            profile=GEO_NORMALIZATION_PROFILE,
            pack_id="geo",
            small_prefixes=None,
        )
        # 'AND' must produce a hit with code_shaped=True.
        hits = automaton.find("AND")
        and_hits = [h for h in hits if h.surface == "AND"]
        assert and_hits, f"Expected a hit for 'AND', got {hits}"
        assert and_hits[0].code_shaped, (
            "Hit for all-caps alias 'AND' must have code_shaped=True"
        )
    finally:
        store.close()


def test_code_shaped_false_for_canonical_name(tmp_path: Path) -> None:
    """code_shaped is False for a hit produced by a canonical name pattern."""
    store = _build_code_shaped_store(tmp_path)
    try:
        automaton = PackAutomaton(
            store=store,
            profile=GEO_NORMALIZATION_PROFILE,
            pack_id="geo",
            small_prefixes=None,
        )
        # 'Kenya' is a canonical name — code_shaped must be False.
        hits = automaton.find("Kenya")
        kenya_hits = [h for h in hits if h.surface.lower() == "kenya"]
        assert kenya_hits, f"Expected a hit for 'Kenya', got {hits}"
        assert not kenya_hits[0].code_shaped, (
            "Hit for canonical name 'Kenya' must have code_shaped=False"
        )
    finally:
        store.close()


def test_code_shaped_false_for_canonical_and_alias_collision(tmp_path: Path) -> None:
    """When value_norm is shared by an alias AND a canonical row, code_shaped=False.

    'and' is both Andorra's alias (code-shaped) AND, if added as a canonical
    name for some entity, the combined pattern is NOT code-shaped — the
    all-rows-must-pass rule protects recall.
    """
    db_path = tmp_path / "collision.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE entities (
            entity_id TEXT PRIMARY KEY,
            entity_type TEXT NOT NULL,
            canonical_name TEXT NOT NULL,
            canonical_name_norm TEXT NOT NULL,
            valid_from TEXT,
            valid_until TEXT
        );
        CREATE TABLE names (
            entity_id TEXT NOT NULL,
            name_kind TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            lang TEXT,
            script TEXT,
            is_preferred INTEGER DEFAULT 0
        );
        CREATE TABLE codes (
            entity_id TEXT NOT NULL,
            system TEXT NOT NULL,
            value TEXT NOT NULL,
            value_norm TEXT NOT NULL,
            PRIMARY KEY (entity_id, system)
        );
        CREATE TABLE relations (
            entity_id TEXT NOT NULL,
            relation_type TEXT NOT NULL,
            target_id TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);

        INSERT INTO entities VALUES
            ('country/AND', 'geo.country', 'Andorra', 'andorra', NULL, NULL),
            ('place/AND',   'geo.country', 'And',     'and',     NULL, NULL);

        INSERT INTO names VALUES
            -- code-shaped alias
            ('country/AND', 'alias',     'AND', 'and', NULL, NULL, 0),
            -- canonical name for same surface — poisons code_shaped to False
            ('place/AND',   'canonical', 'And', 'and', 'en', NULL, 1);
        """
    )
    conn.commit()
    conn.close()
    store = SQLiteEntityStore(db_path)
    try:
        automaton = PackAutomaton(
            store=store,
            profile=GEO_NORMALIZATION_PROFILE,
            pack_id="geo",
            small_prefixes=None,
        )
        hits = automaton.find("AND")
        and_hits = [h for h in hits if h.surface == "AND"]
        assert and_hits, f"Expected a hit for 'AND' in collision fixture, got {hits}"
        # Because 'and' value_norm has both an alias row (code-shaped) AND a
        # canonical row (not code-shaped), the pattern must not be code_shaped.
        assert not and_hits[0].code_shaped, (
            "Pattern shared by alias+canonical must have code_shaped=False (recall guard)"
        )
    finally:
        store.close()


def test_code_shaped_true_for_org_alias(tmp_path: Path) -> None:
    """code_shaped is True for an all-caps alias in the org pack (pack-agnostic)."""
    store = _build_org_code_shaped_store(tmp_path)
    try:
        automaton = PackAutomaton(
            store=store,
            profile=ORG_NORMALIZATION_PROFILE,
            pack_id="org",
            small_prefixes=None,
        )
        hits = automaton.find("GAP")
        gap_hits = [h for h in hits if h.surface == "GAP"]
        assert gap_hits, f"Expected a hit for 'GAP', got {hits}"
        assert gap_hits[0].code_shaped, (
            "Hit for all-caps org alias 'GAP' must have code_shaped=True"
        )
    finally:
        store.close()


# ---------------------------------------------------------------------------
# SMALL gating reduces pattern enumeration
# ---------------------------------------------------------------------------


def test_small_gating_reduces_patterns(
    countries_store: SQLiteEntityStore,
) -> None:
    """SMALL build enumerates fewer (or equal) patterns than the full build."""
    from resolvekit._packs._places import _SMALL_ENTITY_TYPE_PREFIXES

    small_automaton = PackAutomaton(
        store=countries_store,
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_prefixes=_SMALL_ENTITY_TYPE_PREFIXES,
    )
    full_automaton = PackAutomaton(
        store=countries_store,
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_prefixes=None,
    )

    # For the countries-only store, all entities ARE geo.country, so both
    # builds should have the same count.  But the SMALL build must never
    # exceed the full build.
    assert small_automaton.pattern_count <= full_automaton.pattern_count, (
        f"SMALL ({small_automaton.pattern_count}) > FULL ({full_automaton.pattern_count})"
    )
    # Sanity: both builds must have at least one pattern.
    assert small_automaton.pattern_count > 0
    assert full_automaton.pattern_count > 0


def test_small_gating_excludes_non_small_types(tmp_path: Path) -> None:
    """SMALL build with prefix filter excludes admin1 names from a mixed store."""
    store = _build_synthetic_store(tmp_path)
    try:
        # Build SMALL (country-only).
        small_automaton = PackAutomaton(
            store=store,
            profile=GEO_NORMALIZATION_PROFILE,
            pack_id="geo",
            small_prefixes=frozenset({"geo.country"}),
        )
        # Build FULL.
        full_automaton = PackAutomaton(
            store=store,
            profile=GEO_NORMALIZATION_PROFILE,
            pack_id="geo",
            small_prefixes=None,
        )
        # Full has more patterns (includes "nairobi county" from admin1).
        assert full_automaton.pattern_count > small_automaton.pattern_count, (
            f"Full ({full_automaton.pattern_count}) should exceed "
            f"small ({small_automaton.pattern_count}) with mixed store"
        )
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Test — build_or_get_automaton cache
# ---------------------------------------------------------------------------


def test_build_or_get_automaton_caches(
    countries_store: SQLiteEntityStore,
) -> None:
    """build_or_get_automaton returns the same object on repeated calls."""
    from resolvekit._core.parse.automaton import build_or_get_automaton, invalidate
    from resolvekit._packs._places import _SMALL_ENTITY_TYPE_PREFIXES

    a1 = build_or_get_automaton(
        store=countries_store,
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_or_full="small",
        small_prefixes=_SMALL_ENTITY_TYPE_PREFIXES,
        data_version_summary="v1",
    )
    a2 = build_or_get_automaton(
        store=countries_store,
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_or_full="small",
        small_prefixes=_SMALL_ENTITY_TYPE_PREFIXES,
        data_version_summary="v1",
    )
    assert a1 is a2

    # After invalidation, a new build is returned.
    invalidate(countries_store)
    a3 = build_or_get_automaton(
        store=countries_store,
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_or_full="small",
        small_prefixes=_SMALL_ENTITY_TYPE_PREFIXES,
        data_version_summary="v1",
    )
    assert a3 is not a1


def test_automaton_cache_uses_effective_index_inputs(tmp_path: Path) -> None:
    from resolvekit._core.parse.automaton import build_or_get_automaton, invalidate

    class CustomProfile(NormalizationProfile):
        labels: list[str]

    with closing(_build_org_store(tmp_path)) as store:

        def automaton(
            profile: NormalizationProfile, pack_id: str, prefix: str
        ) -> PackAutomaton:
            return build_or_get_automaton(
                store=store,
                profile=profile,
                pack_id=pack_id,
                small_or_full="small",
                small_prefixes=frozenset({prefix}),
                data_version_summary="same-store-version",
            )

        try:
            profile = CustomProfile(strip_punctuation=True, labels=["not hashable"])
            first = automaton(profile, "org", "org.company")
            (hit,) = first.find("an AT&T office")
            assert (hit.start, hit.end, hit.surface, hit.pack_id) == (
                3,
                7,
                "AT&T",
                "org",
            )
            assert first is automaton(ORG_NORMALIZATION_PROFILE, "org", "org.company")
            assert not automaton(NormalizationProfile(), "org", "org.company").find(
                "AT&T"
            )
            assert not automaton(profile, "org", "org.igo").find("AT&T")
            (other,) = automaton(profile, "custom", "org.company").find("AT&T")
            assert other.pack_id == "custom"

            invalidate(store)
            assert first is not automaton(profile, "org", "org.company")
        finally:
            invalidate(store)


def test_automaton_cache_bounds_scoped_entries_per_store(tmp_path: Path) -> None:
    from resolvekit._core.parse.automaton import (
        _AUTOMATON_CACHE,
        _MAX_SCOPED_AUTOMATA,
        build_or_get_automaton,
        invalidate,
    )

    with closing(_build_org_store(tmp_path)) as store:

        def automaton(prefixes: frozenset[str] | None) -> PackAutomaton:
            return build_or_get_automaton(
                store=store,
                profile=ORG_NORMALIZATION_PROFILE,
                pack_id="org",
                small_or_full="full" if prefixes is None else "small",
                small_prefixes=prefixes,
                data_version_summary="v",
            )

        try:
            full = automaton(None)
            scopes = [frozenset({f"org.t{i}"}) for i in range(_MAX_SCOPED_AUTOMATA + 2)]
            first = automaton(scopes[0])
            for scope in scopes[1:]:
                automaton(scope)
                automaton(scopes[0])  # keep the first scope recently used

            kept = {key[3] for key in _AUTOMATON_CACHE[id(store)]}
            assert len(kept - {None}) == _MAX_SCOPED_AUTOMATA
            assert None in kept
            assert automaton(None) is full
            assert automaton(scopes[0]) is first
            assert scopes[1] not in kept
        finally:
            invalidate(store)


class _EqualStore:  # noqa: PLW1641  # it must have no hash
    """A store that compares equal to every other and so has no hash."""

    __slots__ = ("__weakref__", "name")

    def __init__(self, name: str) -> None:
        self.name = name

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _EqualStore)

    def iter_names(self, **_: object) -> Iterator[tuple[str, str, str, str]]:
        yield self.name.lower(), f"geo/{self.name}", "canonical", self.name


class _SlottedStore:
    """A store that allows no weak reference."""

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name

    iter_names = _EqualStore.iter_names


@pytest.mark.parametrize("kind", [_EqualStore, _SlottedStore])
def test_each_custom_store_gets_its_own_automaton(kind: Callable[[str], Any]) -> None:
    from resolvekit._core.parse.automaton import build_or_get_automaton, invalidate

    def names_found(store: Any) -> list[str]:
        automaton = build_or_get_automaton(
            store=store,
            profile=GEO_NORMALIZATION_PROFILE,
            pack_id="geo",
            small_or_full="full",
            small_prefixes=None,
            data_version_summary="v",
        )
        return [hit.surface for hit in automaton.find("Aster and Birch")]

    kept = kind("Birch")
    # A new store can get the address, and so the ID, of one that was dropped.
    for name in ("Aster", "Birch", "Aster"):
        store = kind(name)
        assert names_found(store) == names_found(store) == [name]
        assert names_found(kept) == ["Birch"]
        invalidate(store)
        assert names_found(store) == [name]
        del store
    invalidate(kept)


def test_resolver_close_evicts_automaton_cache(tmp_path: Path) -> None:
    """Resolver.close() evicts its stores' automaton-cache entries.

    Verifies the `invalidate()` seam — the same call Resolver.close() makes —
    removes the entry and does not strong-ref the store indefinitely.
    """
    from resolvekit._core.parse.automaton import (
        _AUTOMATON_CACHE,
        build_or_get_automaton,
    )
    from resolvekit._packs._places import _SMALL_ENTITY_TYPE_PREFIXES

    store = _build_synthetic_store(tmp_path)

    # Populate the cache with an entry for this store.
    build_or_get_automaton(
        store=store,
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_or_full="small",
        small_prefixes=_SMALL_ENTITY_TYPE_PREFIXES,
        data_version_summary="test",
    )
    before_size = len(_AUTOMATON_CACHE)
    assert id(store) in _AUTOMATON_CACHE, "Cache should contain an entry for this store"

    from resolvekit._core.parse.automaton import invalidate

    invalidate(store)
    after_size = len(_AUTOMATON_CACHE)
    assert after_size < before_size, (
        f"Cache should shrink after invalidate: before={before_size}, after={after_size}"
    )
    assert id(store) not in _AUTOMATON_CACHE, (
        "No cache entries should remain for the evicted store"
    )


def test_resolver_close_evicts_via_resolver(tmp_path: Path) -> None:
    """Resolver.close() path evicts automaton-cache entries for its stores.

    Builds a real Resolver, calls parse() to populate the cache, then
    asserts the cache loses the entries after close().
    """
    import json
    import sqlite3

    from resolvekit._core.parse.automaton import _AUTOMATON_CACHE

    # Build a minimal datapack.
    db_path = tmp_path / "entities.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE entities (
            entity_id TEXT PRIMARY KEY, entity_type TEXT NOT NULL,
            canonical_name TEXT NOT NULL, canonical_name_norm TEXT NOT NULL,
            valid_from TEXT, valid_until TEXT
        );
        CREATE TABLE names (
            entity_id TEXT NOT NULL, name_kind TEXT NOT NULL, value TEXT NOT NULL,
            value_norm TEXT NOT NULL, lang TEXT, is_preferred INTEGER DEFAULT 0
        );
        CREATE TABLE codes (
            entity_id TEXT NOT NULL, system TEXT NOT NULL,
            value TEXT NOT NULL, value_norm TEXT NOT NULL,
            PRIMARY KEY (entity_id, system)
        );
        CREATE TABLE relations (
            entity_id TEXT NOT NULL, relation_type TEXT NOT NULL, target_id TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE names_fts USING fts5(entity_id, value_norm);
        INSERT INTO entities VALUES ('country/KEN', 'geo.country', 'Kenya', 'kenya', NULL, NULL);
        INSERT INTO names VALUES ('country/KEN', 'canonical', 'Kenya', 'kenya', 'en', 1);
        INSERT INTO names_fts(entity_id, value_norm) VALUES ('country/KEN', 'kenya');
        """
    )
    conn.commit()
    conn.close()
    (tmp_path / "metadata.json").write_text(
        json.dumps(
            {
                "datapack_id": "automaton_close_test",
                "module_id": "geo.countries",
                "domain_pack_id": "geo",
                "entity_schema_version": "1.0",
                "feature_schema_version": "geo.features.v1",
                "normalizer_version": NORMALIZER_VERSION,
                "index_versions": {"fts": "fts5", "symspell": None},
                "build_timestamp": "2026-06-04T00:00:00Z",
                "source_datasets": ["close-test"],
            }
        )
    )

    from resolvekit._core.api.resolver import Resolver

    # A running warm-up would own the cleanup, so close() would return first.
    resolver = Resolver.from_datapacks(datapack_paths=[tmp_path], warm=False)
    # parse() builds and caches the automaton for this store.
    resolver.parse("Kenya")

    store = resolver._runner.store_for_domain("geo")
    assert id(store) in _AUTOMATON_CACHE, "Cache should have an entry after parse()"
    before_size = len(_AUTOMATON_CACHE)

    resolver.close()

    after_size = len(_AUTOMATON_CACHE)
    assert after_size < before_size, (
        f"Cache should shrink after resolver.close(): before={before_size}, after={after_size}"
    )
    assert id(store) not in _AUTOMATON_CACHE, (
        "No cache entries should remain for the closed resolver's store"
    )


# ---------------------------------------------------------------------------
# Casefold-expansion: ß → ss splits
# ---------------------------------------------------------------------------


class _WeisStore:
    """Minimal fake store yielding one name: 'Weis' (value_norm='weis').

    Simulates a city gazetteer whose entry normalizes to 'weis', which is
    a prefix of 'weiss' (the casefold of 'Weiß').
    """

    def iter_names(
        self,
        entity_type_prefixes=None,
        with_name_meta: bool = False,
    ):
        if with_name_meta:
            yield ("weis", "city/WEIS1", "name", "Weis")
        else:
            yield ("weis", "city/WEIS1")


def test_casefold_split_raw_surface_is_clean() -> None:
    """Automaton hit on 'weis' pattern fired via 'Weiß' carries the full raw token.

    'Weiß' casefolds to 'weiss'; the pattern 'weis' matches normalized span [ns,
    ns+4) which ends between the two 's' chars both mapped to raw ß.  The raw
    surface recovery raw[start:end] must equal 'Weiß' — never a split fragment.

    The round-trip invariant is documented to break for such mid-expansion spans
    (normalize_aligned('Weiß')[0]='weiss' ≠ matched pattern 'weis'), but offset
    corruption must NOT occur in the public output.
    """
    automaton = PackAutomaton(
        store=_WeisStore(),
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_prefixes=None,
    )
    raw = "I visited Weiß yesterday"
    hits = automaton.find(raw)

    assert len(hits) == 1, f"Expected exactly 1 hit, got {hits}"
    hit = hits[0]

    # The surface recovered from raw offsets must be the full raw token.
    recovered = raw[hit.start : hit.end]
    assert recovered == "Weiß", (
        f"Hit surface sliced from raw must be 'Weiß', got {recovered!r}; "
        f"start={hit.start}, end={hit.end}"
    )
    assert hit.surface == "Weiß", f"_RawHit.surface must be 'Weiß', got {hit.surface!r}"
    assert hit.start == raw.index("Weiß"), "start offset must point to W"
    assert hit.end == hit.start + len("Weiß"), "end offset must be one-past ß"


def test_casefold_split_no_spurious_hit_mid_word() -> None:
    """'weis' pattern does NOT fire inside 'Weißwurst' (word boundary blocks it)."""
    automaton = PackAutomaton(
        store=_WeisStore(),
        profile=GEO_NORMALIZATION_PROFILE,
        pack_id="geo",
        small_prefixes=None,
    )
    # 'Weißwurst': the raw span for 'weis' expansion ends inside the word.
    hits = automaton.find("Weißwurst is a sausage")
    assert not hits, (
        f"Pattern 'weis' must not fire inside 'Weißwurst' (word-boundary), got {hits}"
    )
