"""stage_enrich rebuilds FTS after both the per-domain and the OECD passes.

The tests drive stage_enrich through a ``SimpleNamespace`` context, because it is
what collects the databases that need a rebuild. A rebuild before the OECD pass
would leave the names that pass adds out of the index.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from resolvekit._core.util.normalization import TextNormalizer
from resolvekit.builder.formal_names import COUNTRY_ENTITY_TYPE
from resolvekit.builder.pipeline.contribution import GraphContribution, name_row
from resolvekit.builder.pipeline.enrich import stage_enrich

# Schema as in test_oecd_dac.py and the geo DB

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entities (
    entity_id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    canonical_name_norm TEXT NOT NULL,
    valid_from TEXT,
    valid_until TEXT,
    attrs_json TEXT
);
CREATE TABLE IF NOT EXISTS names (
    entity_id TEXT NOT NULL,
    name_kind TEXT NOT NULL,
    value TEXT NOT NULL,
    value_norm TEXT NOT NULL,
    lang TEXT NOT NULL DEFAULT '',
    script TEXT NOT NULL DEFAULT '',
    is_preferred INTEGER DEFAULT 0,
    PRIMARY KEY (entity_id, name_kind, value_norm, lang, script)
);
CREATE TABLE IF NOT EXISTS codes (
    entity_id TEXT NOT NULL,
    system TEXT NOT NULL,
    value TEXT NOT NULL,
    value_norm TEXT NOT NULL,
    PRIMARY KEY (entity_id, system)
);
CREATE TABLE IF NOT EXISTS relations (
    entity_id TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    valid_from TEXT,
    valid_until TEXT,
    PRIMARY KEY (entity_id, relation_type, target_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS names_fts USING fts5(
    entity_id,
    value_norm,
    content='names',
    content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 1'
);
"""

_ZERO_DOMAIN_DELTA: dict[str, int] = {
    "entities": 0,
    "names": 0,
    "codes": 0,
    "relations": 0,
}


def _build_geo_db(tmp_path: Path) -> Path:
    """Seed a minimal geo SQLite with one country entity and its iso3 code."""
    normalizer = TextNormalizer()
    db = tmp_path / "geo.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript(_SCHEMA)
    canonical = "Türkiye"
    conn.execute(
        "INSERT OR IGNORE INTO entities VALUES (?, ?, ?, ?, NULL, NULL, '{}')",
        ("country/TUR", "geo.country", canonical, normalizer.normalize(canonical)),
    )
    # _iso3_to_entity_id in oecd_dac.py looks up uppercase 'TUR'. With this row the
    # OECD pass resolves to country/TUR instead of creating a geo.region/oecd:* one.
    conn.execute(
        "INSERT OR IGNORE INTO codes VALUES (?, 'iso3', ?, ?)",
        ("country/TUR", "TUR", "tur"),
    )
    conn.commit()
    conn.close()
    return db


def _query_fts(db: Path, match_token: str) -> list[tuple[str]]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(
            "SELECT entity_id FROM names_fts WHERE names_fts MATCH ?",
            (match_token,),
        ).fetchall()
    finally:
        conn.close()


def _geo_only_context() -> SimpleNamespace:
    """Stub BuildContext with one geo recipe and a no-op state.set_meta."""
    return SimpleNamespace(
        plan=SimpleNamespace(recipes=[SimpleNamespace(domain="geo")]),
        state=SimpleNamespace(set_meta=lambda *a, **k: None),
    )


def _patch_enrich_for_geo(monkeypatch: pytest.MonkeyPatch, geo_db: Path) -> None:
    """Point geo enrichment at the seeded DB with one per-domain adder.

    The caller patches the OECD pass.
    """
    import resolvekit.builder.pipeline.enrich as enrich_mod

    monkeypatch.setattr(
        enrich_mod,
        "canonical_staging_db",
        lambda ctx, domain: geo_db if domain == "geo" else None,
    )
    monkeypatch.setattr(
        enrich_mod,
        "_ENRICHERS",
        {COUNTRY_ENTITY_TYPE: [_fake_per_domain_adder]},
    )


_normalizer = TextNormalizer()

# Like a real enricher, the fake writes nothing and does not rebuild FTS. The stage
# applies contributions and rebuilds after all passes.
_PER_DOMAIN_VALUE = "Republic of Türkiye"
_PER_DOMAIN_VALUE_NORM = _normalizer.normalize(_PER_DOMAIN_VALUE)


def _fake_per_domain_adder(db_path: Path) -> GraphContribution:
    return GraphContribution(
        names=[
            {
                "entity_id": "country/TUR",
                "name_kind": "formal",
                "value": _PER_DOMAIN_VALUE,
                "value_norm": _PER_DOMAIN_VALUE_NORM,
                "lang": "en",
                "script": "",
                "is_preferred": 0,
            }
        ]
    )


# The OECD recipient alias. stage_enrich rebuilds FTS for the OECD pass only when
# deltas["names"] != 0.
_OECD_VALUE = "Türkiye"
_OECD_VALUE_NORM = _normalizer.normalize(_OECD_VALUE)


def _fake_oecd(
    *, geo_db: Path | None, org_db: Path | None
) -> dict[str, GraphContribution]:
    return {
        "geo": GraphContribution(
            names=[
                {
                    "entity_id": "country/TUR",
                    "name_kind": "alias",
                    "value": _OECD_VALUE,
                    "value_norm": _OECD_VALUE_NORM,
                    "lang": "en",
                    "script": "",
                    "is_preferred": 0,
                },
                name_row("country/TUR", "Asia  Minor ", value_norm="asia minor"),
            ]
        ),
        "org": GraphContribution(),
    }


@pytest.mark.unit
def test_oecd_name_indexed_after_stage_enrich(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A name added by the OECD pass is in names_fts after stage_enrich."""
    geo_db = _build_geo_db(tmp_path)
    context = _geo_only_context()
    _patch_enrich_for_geo(monkeypatch, geo_db)
    monkeypatch.setattr(
        "resolvekit.builder.pipeline.enrich.build_oecd_contributions", _fake_oecd
    )

    stage_enrich(context)

    # The tokenizer is 'unicode61 remove_diacritics 1', so 'türkiye' and 'republic
    # of türkiye' both hold the token 'turkiye'. One row means the OECD name was
    # written after the rebuild.
    oecd_hits = _query_fts(geo_db, _OECD_VALUE_NORM)
    assert len(oecd_hits) == 2, (
        f"Expected 2 rows in names_fts matching '{_OECD_VALUE_NORM}' (per-domain + OECD); "
        f"got {len(oecd_hits)}: {oecd_hits!r}. "
        f"If len==1, the OECD name was not indexed — classic deferred-rebuild regression."
    )
    assert all(row == ("country/TUR",) for row in oecd_hits), (
        f"Unexpected entity_id in names_fts MATCH hits: {oecd_hits!r}"
    )

    with closing(sqlite3.connect(geo_db)) as db:
        names = {value for (value,) in db.execute("SELECT value FROM names")}
    assert "Asia Minor" in names

    # A phrase query, so FTS5 does not read it as an AND of three tokens.
    per_domain_phrase = f'"{_PER_DOMAIN_VALUE_NORM}"'
    domain_hits = _query_fts(geo_db, per_domain_phrase)
    assert domain_hits == [("country/TUR",)], (
        f"Per-domain name '{_PER_DOMAIN_VALUE_NORM}' not found in names_fts; "
        f"got: {domain_hits!r}"
    )


@pytest.mark.unit
def test_per_domain_name_indexed_without_oecd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A per-domain name is indexed with no OECD pass.

    If this passes and the test above fails, the fault is in the OECD ordering.
    """
    geo_db = _build_geo_db(tmp_path)
    context = _geo_only_context()
    _patch_enrich_for_geo(monkeypatch, geo_db)
    # An empty OECD pass triggers no rebuild of its own.
    monkeypatch.setattr(
        "resolvekit.builder.pipeline.enrich.build_oecd_contributions",
        lambda *, geo_db, org_db: {
            "geo": GraphContribution(),
            "org": GraphContribution(),
        },
    )

    stage_enrich(context)

    per_domain_phrase = f'"{_PER_DOMAIN_VALUE_NORM}"'
    hits = _query_fts(geo_db, per_domain_phrase)
    assert hits == [("country/TUR",)], (
        f"Per-domain name not indexed without OECD pass; got: {hits!r}"
    )
