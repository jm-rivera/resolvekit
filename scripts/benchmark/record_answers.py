"""Record what ResolveKit answers for a fixed set of inputs.

``tests/integration/test_recorded_answers.py`` recomputes the answers and
compares them with the files in ``tests/fixtures/recorded_answers/``. There is one
JSON Lines file for each surface, and one row per input. A row holds the input, its
labels and the answer of three resolvers over the bundled packs: ``geo``, ``org`` and
``both``. The rows of ``custom`` have two others. The answers are those that the
package gives, and not all of them are correct.

Answers, by file:

* ``resolve``: ``[status, entity_id, match_tier, is_spelling_correction,
  score, reason_codes, top_3_candidate_ids]``
* ``suggest``: ``[[entity_id, match_class, fuzzy_score], ...]`` (top 5)
* ``snap``: the entity ID of the accepted candidate, or ``null``
* ``parse``: ``[[[start, end, entity_id, status, score, corrected], ...],
  [[start, end, drop_reason], ...]]``
* ``bulk``: the ``resolve`` answer of one value, or its output if ``options`` has
  ``to``. The rows of a category are the values of one ``bulk()`` call.
* ``context``: the answer of the method in ``via``, called with ``options``, which hold
  a context or another filter.
* ``custom``: as ``context``, over the records in ``custom_records.json``. The resolver
  ``custom`` holds only those, and ``all`` also holds the bundled packs.

An answer ``{"error": name}`` is the error that the call raised.

``resolve`` rows also carry ``expect`` (the entity IDs that are correct) or
``missing`` (the name is not in the bundled catalogue). ``gates.json`` holds five
counts for each resolver. The test fails if ``wrong_missing`` (resolved ``missing``
rows) or ``wrong_known`` (rows resolved to an entity outside ``expect``) rises, or
if the rows resolved to an ``expect`` entity fall, in all (``correct_known``) or
among names with one or two wrong letters (``correct_typo1``, ``correct_typo2``).

Refresh the recorded answers after an intended change in behaviour::

    uv run python -m scripts.benchmark.record_answers --write

``--write`` keeps the inputs. It refuses to loosen a gate unless
``--allow-worse-gates`` is also given. To redraw the inputs from
``benchmarks/data`` and the bundled packs (fixed seed, needs polars), except those of
``custom``, which are written by hand::

    uv run python -m scripts.benchmark.record_answers --draw --write
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import string
import sys
import unicodedata
import warnings
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager
from itertools import groupby
from pathlib import Path
from typing import Any

import numpy as np
from rapidfuzz.distance import OSA

import resolvekit
from resolvekit import EntityRecord, ResolutionResult, Resolver, ResolverSpec
from resolvekit.errors import ResolverError
from resolvekit.specs import Column, Modules, RecordSource

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "recorded_answers"
GATES = FIXTURES / "gates.json"
CUSTOM_RECORDS = FIXTURES / "custom_records.json"
SURFACES = ("resolve", "suggest", "snap", "parse", "bulk", "context", "custom")
SEED = 20261223

# The modules that Resolver.auto() loads, by domain.
_GEO = ("geo.countries", "geo.regions", "geo.continents", "geo.continental_unions")
_ORG = (
    "org.institutions",
    "org.governments",
    "org.companies",
    "org.data_sources",
    "org.political_parties",
)
MODULES = {"geo": _GEO, "org": _ORG, "both": _GEO + _ORG}
# The resolvers over the custom records, alone and beside the bundled modules.
_CUSTOM = {"custom": (), "all": MODULES["both"]}
_FIELDS = (
    "status",
    "entity_id",
    "tier",
    "corrected",
    "score",
    "reasons",
    "candidates",
)

type Row = dict[str, Any]


@contextmanager
def open_resolvers() -> Iterator[dict[str, Resolver]]:
    """Open the resolvers over the bundled data and over the custom records."""
    records = json.loads(CUSTOM_RECORDS.read_text(encoding="utf-8"))
    table = RecordSource(
        "projects",
        domain="project",
        name="name",
        id="id",
        aliases="aliases",
        codes=["ref"],
        attrs=["status"],
        entity_type=Column("kind"),
        cache=False,
    )
    resolvers: dict[str, Resolver] = {}
    try:
        for name, modules in MODULES.items():
            resolvers[name] = Resolver.from_modules(
                module_ids=list(modules), warm=False
            )
        for name, modules in _CUSTOM.items():
            shipped = [Modules(modules)] if modules else []
            resolvers[name] = Resolver.from_spec(
                ResolverSpec(sources=[*shipped, table], warm=False),
                inputs={"projects": records},
            )
        yield resolvers
    finally:
        for resolver in resolvers.values():
            resolver.close()


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 6)


def _outcome(result: ResolutionResult) -> list[Any]:
    return [
        result.status.value,
        result.entity_id,
        result.match_tier.value if result.match_tier else None,
        result.is_spelling_correction,
        _round(result.score),
        [reason.value for reason in result.reasons],
        [candidate.entity_id for candidate in result.candidates[:3]],
    ]


def _resolve(resolver: Resolver, row: Row) -> list[Any]:
    return _outcome(resolver.resolve(row["q"], **row.get("options", {})))


def _suggest(resolver: Resolver, row: Row) -> list[Any]:
    return [
        [hit.entity_id, hit.match_class.value, _round(hit.fuzzy_score)]
        for hit in resolver.suggest(row["q"], top_k=5, **row.get("options", {}))
    ]


def _snap(resolver: Resolver, row: Row) -> Any:
    entity = resolver.snap(
        query=row["q"],
        candidates=row["candidates"],
        to=EntityRecord,
        **row.get("options", {}),
    )
    return entity and entity.entity_id


def _parse(resolver: Resolver, row: Row) -> list[Any]:
    parsed = resolver.parse(
        row["q"],
        include_nil=True,
        correct_spelling=row["spelling"],
        **row.get("options", {}),
    )
    return [
        [
            [
                e.start,
                e.end,
                e.entity_id,
                e.status.value,
                _round(e.score),
                e.is_spelling_correction,
            ]
            for e in parsed.entities
        ],
        [[d.start, d.end, d.reason] for d in parsed.dropped_spans],
    ]


_ANSWER: dict[str, Callable[[Resolver, Row], Any]] = {
    "resolve": _resolve,
    "suggest": _suggest,
    "snap": _snap,
    "parse": _parse,
}


def _answer_each(surface: str, resolver: Resolver, rows: list[Row]) -> list[Any]:
    """Answer each row with a call of its own."""
    answers = []
    for row in rows:
        try:
            answers.append(_ANSWER[row.get("via", surface)](resolver, row))
        except ResolverError as error:
            answers.append({"error": type(error).__name__})
    return answers


def _answer_bulk(resolver: Resolver, rows: list[Row]) -> list[Any]:
    """Answer the rows of each category with one ``bulk()`` call.

    ``row_context`` holds the context of one row, which the call gets as columns.
    """
    answers = []
    for _, group in groupby(rows, key=lambda row: row["cat"]):
        batch = list(group)
        options = dict(batch[0].get("options", {}))
        if "row_context" in batch[0]:
            options["context"] = {
                key: np.array([r["row_context"][key] for r in batch], dtype=object)
                for key in batch[0]["row_context"]
            }
        try:
            found = resolver.bulk(values=[row["q"] for row in batch], **options)
        except ResolverError as error:
            answers += [{"error": type(error).__name__}] * len(batch)
            continue
        answers += found if "to" in options else map(_outcome, found.source)
    return answers


def answer(surface: str, rows: list[Row], resolvers: dict[str, Resolver]) -> list[Row]:
    """Return *rows* with the answer of each resolver of the surface recomputed."""
    rows = [dict(row) for row in rows]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for name in _CUSTOM if surface == "custom" else MODULES:
            answers = (
                _answer_bulk(resolvers[name], rows)
                if surface == "bulk"
                else _answer_each(surface, resolvers[name], rows)
            )
            for row, found in zip(rows, answers, strict=True):
                row[name] = found
    return rows


def load(surface: str) -> list[Row]:
    """Read the recorded rows of one surface."""
    text = (FIXTURES / f"{surface}.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def _dump(surface: str, rows: list[Row]) -> None:
    lines = [json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in rows]
    path = FIXTURES / f"{surface}.jsonl"
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def _changes(recorded: Row, current: Row) -> Iterator[tuple[str, str, Any, Any]]:
    for name in [n for n in (*MODULES, *_CUSTOM) if n in recorded]:
        before, after = recorded[name], current[name]
        if before == after:
            continue
        # Only a resolve answer is a list that starts with a status string.
        if all(
            isinstance(a, list) and a and isinstance(a[0], str) for a in (before, after)
        ):
            for field, old, new in zip(_FIELDS, before, after, strict=True):
                if old != new:
                    yield name, field, old, new
        else:
            yield name, "answer", before, after


def describe_changes(
    recorded: list[Row], current: list[Row], *, show: int = 20
) -> str | None:
    """Summarize the differences between two sets of rows, or return ``None``."""
    fields: dict[str, int] = {}
    examples: list[str] = []
    changed = 0
    for old, new in zip(recorded, current, strict=True):
        found = list(_changes(old, new))
        if not found:
            continue
        changed += 1
        for field in sorted({field for _, field, _, _ in found}):
            fields[field] = fields.get(field, 0) + 1
        if len(examples) < show:
            detail = "; ".join(
                f"{name}.{field}: {before!r} -> {after!r}"
                for name, field, before, after in found
            )
            examples.append(f"  {old['q']!r} [{old['cat']}] {detail}")
    if not changed:
        return None
    by_field = ", ".join(f"{field}={count}" for field, count in sorted(fields.items()))
    return "\n".join([f"{changed} rows changed. Rows by field: {by_field}", *examples])


# Each gate, with whether a higher count is worse, and what it counts.
_GATES = {
    "wrong_missing": (True, "wrong matches among missing names"),
    "wrong_known": (True, "wrong entities among known names"),
    "correct_known": (False, "correct matches among known names"),
    "correct_typo1": (False, "correct matches among names with one wrong letter"),
    "correct_typo2": (False, "correct matches among names with two wrong letters"),
}


def gate_counts(rows: list[Row]) -> dict[str, dict[str, int]]:
    """Count the right and wrong matches of the labelled rows, for each gate.

    Raises:
        ValueError: If a gate has no labelled row to count.
    """
    missing = [r for r in rows if r.get("missing")]
    known = [r for r in rows if r.get("expect")]
    typos = {n: [r for r in known if f"typo{n}" in r["cat"].split("_")] for n in (1, 2)}
    sizes = {
        "missing": len(missing),
        "known": len(known),
        "typo1": len(typos[1]),
        "typo2": len(typos[2]),
    }
    if not all(sizes.values()):
        raise ValueError(f"empty labelled set: {sizes}")

    def correct(name: str, chosen: list[Row]) -> int:
        return sum(
            r[name][0] == "resolved" and r[name][1] in r["expect"] for r in chosen
        )

    return {
        name: {
            "wrong_missing": sum(r[name][0] == "resolved" for r in missing),
            "wrong_known": sum(r[name][0] == "resolved" for r in known)
            - correct(name, known),
            "correct_known": correct(name, known),
            "correct_typo1": correct(name, typos[1]),
            "correct_typo2": correct(name, typos[2]),
        }
        for name in MODULES
    }


def load_gates() -> dict[str, dict[str, int]]:
    """Read the gate baseline."""
    return json.loads(GATES.read_text(encoding="utf-8"))


def gate_failures(
    baseline: dict[str, dict[str, int]], current: dict[str, dict[str, int]]
) -> list[str]:
    """Return one message for each gate that is worse than its baseline.

    Raises:
        KeyError: If the baseline lacks a resolver or a count.
    """
    failures = []
    for name, counts in current.items():
        for gate, (higher_is_worse, label) in _GATES.items():
            before, after = baseline[name][gate], counts[gate]
            if (after > before) if higher_is_worse else (after < before):
                verb = "rose" if higher_is_worse else "fell"
                failures.append(f"{name}: {label} {verb} from {before} to {after}")
    return failures


# Drawing the inputs


def _fold(text: str) -> str:
    """Loose key for deciding whether a text names something in the catalogue."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if c.isalnum())


class _Catalogue:
    """Names and codes of the bundled packs, read straight from SQLite."""

    def __init__(self) -> None:
        self.ids: set[str] = set()
        self.index: dict[str, set[str]] = {}
        self.folded: set[str] = set()
        self.canonical: dict[str, list[str]] = {}
        self.aliases: dict[str, list[str]] = {}
        self.codes: dict[str, list[str]] = {}
        self.types: dict[str, str] = {}
        self.parents: dict[str, list[str]] = {}
        self.dated: list[str] = []
        data = Path(resolvekit.__file__).parent / "_data"
        for module in MODULES["both"]:
            domain, tier = module.split(".")
            path = data / domain / tier / "entities.sqlite"
            with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
                self._read(db, module)
        self.shared = sorted(
            {
                value
                for names in (*self.canonical.values(), *self.aliases.values())
                for value in names
                if len(self.index[value.casefold()]) > 1
            }
        )

    def _read(self, db: sqlite3.Connection, module: str) -> None:
        canonical = db.execute("SELECT entity_id, canonical_name FROM entities")
        names = db.execute("SELECT entity_id, value, name_kind FROM names")
        codes = db.execute("SELECT entity_id, value, system FROM codes")
        types = db.execute("SELECT entity_id, entity_type FROM entities")
        self.types.update(types.fetchall())
        self.dated += [
            name
            for (name,) in db.execute(
                "SELECT canonical_name FROM entities"
                " WHERE coalesce(valid_from, valid_until) IS NOT NULL ORDER BY 1"
            )
        ]
        for entity_id, parent in db.execute(
            "SELECT entity_id, target_id FROM relations"
            " WHERE relation_type IN ('contained_in', 'subsidiary_of') ORDER BY 1, 2"
        ):
            self.parents.setdefault(entity_id, []).append(parent)
        for entity_id, value in canonical:
            self.ids.add(entity_id)
            self._add(entity_id, value)
            self.canonical.setdefault(module, []).append(value)
        for entity_id, value, kind in names:
            self._add(entity_id, value)
            if kind != "canonical":
                self.aliases.setdefault(module, []).append(value)
        for entity_id, value, system in codes:
            self._add(entity_id, value)
            self.codes.setdefault(system, []).append(value)

    def _add(self, entity_id: str, value: str) -> None:
        self.index.setdefault(value.casefold(), set()).add(entity_id)
        self.folded.add(_fold(value))

    def has(self, text: str) -> bool:
        return _fold(text) in self.folded

    def expect(self, text: str) -> list[str]:
        return sorted(self.index[text.casefold()])

    def names(self, *modules: str, kind: str = "canonical") -> list[str]:
        table = self.canonical if kind == "canonical" else self.aliases
        return sorted({v for m in modules for v in table.get(m, []) if _latin(v)})


def _latin(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return (
        3 <= len(text) <= 60
        and bool(letters)
        and all(unicodedata.name(c, "").startswith("LATIN") for c in letters)
    )


def _edit(text: str, rng: random.Random) -> str:
    """Delete, insert, substitute or swap one letter."""
    i = rng.choice([i for i, c in enumerate(text) if c.isalpha()])
    letter = rng.choice(string.ascii_lowercase.replace(text[i].lower(), ""))
    if text[i].isupper():
        letter = letter.upper()
    op = rng.choice("dist")
    if op == "d":
        return text[:i] + text[i + 1 :]
    if op == "i":
        return text[:i] + letter + text[i:]
    if op == "s" or i + 1 == len(text):
        return text[:i] + letter + text[i + 1 :]
    return text[:i] + text[i + 1] + text[i] + text[i + 2 :]


def _typo(text: str, edits: int, rng: random.Random, cat: _Catalogue) -> str | None:
    """Return *text* with *edits* wrong letters that names nothing, if possible."""
    for _ in range(30):
        typo = text
        for _ in range(edits):
            typo = _edit(typo, rng)
        typo = " ".join(typo.split())
        if OSA.distance(text.casefold(), typo.casefold()) == edits and not cat.has(
            typo
        ):
            return typo
    return None


def _benchmark(name: str) -> list[Row]:
    import polars as pl

    frame = pl.read_parquet(ROOT / "benchmarks" / "data" / f"{name}.parquet")
    return frame.sort("query_id", "query", "language").to_dicts()


class _Draw:
    """Collects distinct inputs in a reproducible order."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.rows: list[Row] = []
        self._seen: set[str] = set()

    def take(self, category: str, count: int, candidates: Iterable[Row]) -> None:
        """Add up to *count* unseen rows, sampled from *candidates*."""
        pool = {r["q"]: r for r in candidates if r["q"] not in self._seen}
        chosen = self.rng.sample(list(pool), min(count, len(pool)))
        self._seen.update(chosen)
        self.rows.extend({"q": q, "cat": category} | pool[q] for q in chosen)


def _label(row: Row, cat: _Catalogue) -> Row:
    """Label a benchmark row from its expected IDs and the bundled catalogue."""
    query, expected = row["query"], sorted(set(row["expected_ids"] or []) & cat.ids)
    if expected and row["category"] != "ambiguous":
        return {"q": query, "expect": expected}
    if not expected and not cat.has(query):
        return {"q": query, "missing": True}
    return {"q": query}


def _draw_resolve(cat: _Catalogue) -> list[Row]:
    draw = _Draw(SEED)
    countries = cat.names("geo.countries")
    regions = cat.names("geo.regions", "geo.continents", "geo.continental_unions")
    orgs = cat.names(*_ORG)
    geo_aliases = cat.names("geo.countries", "geo.continental_unions", kind="alias")
    org_aliases = cat.names(*_ORG, kind="alias")

    def known(texts: Iterable[str]) -> list[Row]:
        return [{"q": t, "expect": cat.expect(t)} for t in texts if t not in cat.shared]

    draw.take("country_name", 110, known(countries))
    draw.take("region_name", 60, known(regions))
    draw.take("org_name", 130, known(orgs))
    for system, count in (
        ("iso2", 40),
        ("iso3", 50),
        ("iso_numeric", 20),
        ("oecd:provider", 15),
        ("m49", 10),
    ):
        codes = sorted(set(cat.codes[system]))
        draw.take("code", count, [{"q": c, "expect": cat.expect(c)} for c in codes])
    draw.take("country_alias", 80, known(geo_aliases))
    draw.take("org_alias", 80, known(org_aliases))
    abbreviations = [
        a
        for a in geo_aliases + org_aliases
        if 2 <= len(a) <= 8 and a.isalpha() and a.isupper()
    ]
    draw.take(
        "abbreviation",
        100,
        [{"q": a, "expect": cat.expect(a)} for a in abbreviations],
    )
    draw.take("shared_name", 60, [{"q": t} for t in cat.shared])
    draw.take("ambiguous", 58, [{"q": r["query"]} for r in _benchmark("ambiguous")])

    for group, names, count in (
        ("country", countries, 110),
        ("region", regions, 35),
        ("org", orgs, 90),
    ):
        long_enough = [n for n in names if sum(map(str.isalpha, n)) >= 4]
        for edits in (1, 2):
            sources = draw.rng.sample(long_enough, min(count + 30, len(long_enough)))
            typos = [
                {"q": t, "expect": cat.expect(s)}
                for s in sources
                if (t := _typo(s, edits, draw.rng, cat))
            ]
            draw.take(f"typo{edits}_{group}", count, typos)

    mixed = countries + orgs
    draw.take("caps_name", 50, known(n.upper() for n in mixed if n.upper() != n))
    for edits in (1, 2):
        sources = draw.rng.sample([n for n in mixed if len(n) >= 4], 80)
        typos = [
            {"q": t, "expect": cat.expect(s)}
            for s in sources
            if (t := _typo(s.upper(), edits, draw.rng, cat))
        ]
        draw.take(f"caps_typo{edits}", 40, typos)

    for group, dataset in (("city", "geo_cities"), ("admin", "geo_admin")):
        rows = _benchmark(dataset)
        for suffix, wanted, count in (("", "canonical", 90), ("_typo", "typo", 90)):
            absent = [
                {"q": r["query"], "missing": True}
                for r in rows
                if r["category"] == wanted and not cat.has(r["query"])
            ]
            draw.take(f"missing_{group}{suffix}", count, absent)

    draw.take(
        "missing_curated",
        60,
        [_label(r, cat) for r in _benchmark("no_match") if r["query"].strip()],
    )
    english = _benchmark("geo_countries_en")
    for category, count in (("heavy_noise", 70), ("prefix_truncation", 30)):
        draw.take(
            f"country_{category}",
            count,
            [_label(r, cat) for r in english if r["category"] == category],
        )
    draw.take(
        "multilingual",
        70,
        [_label(r, cat) for r in _benchmark("geo_countries_multilingual")],
    )
    draw.take("eval_geo", 100, [_label(r, cat) for r in _benchmark("eval_geo")])
    draw.take("eval_org", 25, [_label(r, cat) for r in _benchmark("eval_org")])
    return draw.rows


def _inputs_by_kind(
    resolve: list[Row], rng: random.Random
) -> Callable[[str, int], list[Row]]:
    def pick(prefix: str, count: int) -> list[Row]:
        pool = [r for r in resolve if r["cat"].startswith(prefix)]
        return rng.sample(pool, count)

    return pick


def _draw_suggest(resolve: list[Row]) -> list[Row]:
    draw = _Draw(SEED + 1)
    pick = _inputs_by_kind(resolve, draw.rng)
    for prefix, count in (
        ("country_name", 35),
        ("region_name", 20),
        ("org_name", 35),
        ("org_alias", 10),
        ("typo1", 20),
        ("missing", 15),
    ):
        cut = [
            {"q": r["q"][: draw.rng.randint(3, 9)].rstrip()}
            for r in pick(prefix, count)
        ]
        draw.take(f"prefix_{prefix}", count, cut)
    for prefix, count in (("code", 8), ("abbreviation", 7)):
        draw.take(prefix, count, [{"q": r["q"]} for r in pick(prefix, count)])
    return draw.rows


def _draw_snap(resolve: list[Row], cat: _Catalogue) -> list[Row]:
    draw = _Draw(SEED + 2)
    pick = _inputs_by_kind(resolve, draw.rng)
    labels = cat.names("geo.countries", *_ORG)
    for prefix, count in (
        ("country_name", 10),
        ("country_alias", 15),
        ("typo1_country", 20),
        ("typo2_country", 20),
        ("typo1_org", 15),
        ("typo2_org", 15),
        ("caps", 15),
        ("abbreviation", 10),
        ("missing", 30),
    ):
        rows = []
        for row in pick(prefix, count):
            candidates = draw.rng.sample(labels, 3)
            if expect := row.get("expect"):
                # The right answer is offered as a label or as an entity ID.
                right = next(
                    (n for n in labels if expect[0] in cat.index[n.casefold()]),
                    expect[0],
                )
                candidates.append(right if draw.rng.random() < 0.7 else expect[0])
            draw.rng.shuffle(candidates)
            rows.append({"q": row["q"], "candidates": candidates})
        draw.take(prefix, count, rows)
    return draw.rows


def _draw_parse(resolve: list[Row]) -> list[Row]:
    draw = _Draw(SEED + 3)
    pick = _inputs_by_kind(resolve, draw.rng)
    templates = (
        "Aid from {} to {} rose last year.",
        "The {} office works with {}.",
        "{}, {} and others signed the agreement",
        "FUNDING FOR {} VIA {}",
        "projects in {} financed by {}",
    )
    for first, second, count in (
        ("country_name", "org_name", 25),
        ("org_alias", "country_alias", 20),
        ("typo1_country", "abbreviation", 25),
        ("typo2_country", "region_name", 15),
        ("missing", "country_name", 20),
        ("caps", "code", 15),
    ):
        rows = [
            {
                "q": draw.rng.choice(templates).format(a["q"], b["q"]),
                "spelling": i % 2 == 0,
            }
            for i, (a, b) in enumerate(
                zip(pick(first, count), pick(second, count), strict=True)
            )
        ]
        draw.take(f"{first}+{second}", count, rows)
    curated = [
        {"q": r["query"], "spelling": "spelling" in r["capabilities"]}
        for r in _benchmark("eval_parse")
    ]
    draw.take("eval_parse", 40, curated)
    return draw.rows


def _draw_bulk(resolve: list[Row], cat: _Catalogue) -> list[Row]:
    rng = random.Random(SEED + 4)
    pick = _inputs_by_kind(resolve, rng)
    rows: list[Row] = []

    def call(category: str, values: list[Any], **options: Any) -> None:
        extra = {"options": options} if options else {}
        rows.extend({"q": value, "cat": category} | extra for value in values)

    def sample(*prefixes: str, count: int) -> list[str]:
        return [row["q"] for prefix in prefixes for row in pick(prefix, count)]

    names = ("country_name", "org_name", "region_name")
    mixed = sample(
        *names, "code", "abbreviation", "shared", "typo1", "typo2", "missing", count=10
    )
    call("mixed", [*mixed, *mixed[::9], None, "", "N/A", 42])
    call("exact_only", sample("country_name", "typo1", count=10), min_tier="exact")
    call("one_domain", sample("shared", "org_name", count=10), domain="geo")
    call(
        "output",
        sample(*names, "ambiguous", "missing", count=8),
        to=["iso3", "name"],
        on_ambiguous="best",
    )
    call("preferred", sample("shared", count=20), prefer_types=["org.institution"])
    call(
        "types",
        sample("shared", *names, count=8),
        context={"entity_types": ["geo.country", "org.institution"]},
    )
    for system in ("iso2", "iso3", "oecd:provider", "sec:cik"):
        codes = rng.sample(sorted(set(cat.codes[system])), 8)
        shortened = [code.lstrip("0").lower() for code in codes[:3]]
        call(
            f"from_{system}",
            [*codes, *shortened, *sample("country_name", count=2)],
            from_system=system,
        )
    for i, row in enumerate(pick("country_name", 15) + pick("org_name", 15)):
        code = [row["expect"][0].rpartition("/")[2], "FRA", None][i % 3]
        code = code if code is None or len(code) == 3 else "USA"
        context = {"country": code, "as_of": "2015-06-30" if i % 2 else None}
        rows.append({"q": row["q"], "cat": "row_context", "row_context": context})
    return rows


def _draw_context(resolve: list[Row], cat: _Catalogue) -> list[Row]:
    draw = _Draw(SEED + 5)
    rng = draw.rng
    pick = _inputs_by_kind(resolve, rng)
    rows: list[Row] = []

    def ask(category: str, text: str, **context: Any) -> None:
        options = {"context": context}
        rows.append({"q": text, "cat": category, "via": "resolve", "options": options})

    groups = ("EuropeanUnion", "groups/UN.M49.Africa", "m49/029", "country/FRA")
    # The kinds of input, most of them inside the drawn country or parent.
    for prefix, count in (
        ("country_name", 12),
        ("country_alias", 8),
        ("typo1_country", 12),
        ("typo2_country", 6),
        ("region_name", 10),
        ("org_name", 15),
        ("org_alias", 8),
        ("typo1_org", 10),
        ("abbreviation", 10),
        ("caps", 8),
    ):
        for i, row in enumerate(pick(prefix, count)):
            text, entity_id = row["q"], row["expect"][0]
            parents = cat.parents.get(entity_id, [])
            near = next(
                (e for e in (entity_id, *parents) if e.startswith("country/")),
                "country/USA",
            )
            ask("country", text, country=near.rpartition("/")[2] if i % 4 else "DEU")
            ask("parent", text, parent_ids=parents[:1] or [near])
            ask("parent_group", text, parent_ids=[groups[i % 4]])
            kind = cat.types[entity_id]
            ask("type", text, entity_types=[kind if i % 3 else "geo.region"])
    for i, row in enumerate(pick("shared_name", 40)):
        text = row["q"]
        ask(
            "shared_type",
            text,
            entity_types=[("org.institution", "geo.country")[i % 2]],
        )
        ask("shared_country", text, country=("USA", "DEU", "MEX", "KOR")[i % 4])
    for text in cat.dated:
        for year in (1960, 1992, 2015):
            ask("as_of", text, as_of=f"{year}-06-30")
    for text in ("United Kingdom", "Croatia", "France", "GBR", "Czechia", "DFID"):
        for year in (1960, 2010, 2019, 2024):
            day = f"{year}-06-30"
            ask("as_of_parent", text, as_of=day, parent_ids=["EuropeanUnion"])
            ask("as_of_country", text, as_of=day, country="GB")
    for text in ("Kenya", "Nigerai", "KEN", "Germany", "Brazil", "Kenya Red Cross"):
        for parent in ("groups/UN.M49.Africa", "Africa", "European Union"):
            ask("parent_name", text, parent_ids=[parent])

    snaps = [row for row in _draw_snap(resolve, cat) if row["cat"] != "missing"]
    for i, row in enumerate(rng.sample(snaps, 24)):
        context = [
            {"entity_types": ["geo.country"]},
            {"country": "FR"},
            {"parent_ids": ["groups/UN.M49.Africa"]},
        ][i % 3]
        rows.append(row | {"via": "snap", "options": {"context": context}})
    for i, row in enumerate(rng.sample(_draw_parse(resolve), 36)):
        context = [
            {"entity_types": ["geo.country"]},
            {"parent_ids": ["groups/UN.M49.Africa"]},
            {"as_of": "1990-01-01"},
        ][i % 3]
        rows.append(row | {"via": "parse", "options": {"context": context}})
    for i, row in enumerate(rng.sample(_draw_suggest(resolve), 24)):
        options = [{"entity_type": "geo.country"}, {"domain": "org"}][i % 2]
        rows.append(row | {"via": "suggest", "options": options})
    return rows


def draw_inputs() -> dict[str, list[Row]]:
    """Draw the inputs of every surface, without answers. Those of custom are kept."""
    cat = _Catalogue()
    resolve = _draw_resolve(cat)
    return {
        "resolve": resolve,
        "suggest": _draw_suggest(resolve),
        "snap": _draw_snap(resolve, cat),
        "parse": _draw_parse(resolve),
        "bulk": _draw_bulk(resolve, cat),
        "context": _draw_context(resolve, cat),
        "custom": load("custom"),
    }


def _strip(row: Row) -> Row:
    return {key: value for key, value in row.items() if key not in {*MODULES, *_CUSTOM}}


def main(argv: list[str] | None = None) -> int:
    """Record the answers. See the module docstring."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--write", action="store_true", help="record the answers")
    parser.add_argument("--draw", action="store_true", help="redraw the inputs")
    parser.add_argument("--allow-worse-gates", action="store_true")
    args = parser.parse_args(argv)
    if not args.write:
        parser.error("nothing to do without --write")

    FIXTURES.mkdir(parents=True, exist_ok=True)
    inputs = draw_inputs() if args.draw else {s: load(s) for s in SURFACES}
    with open_resolvers() as resolvers:
        recorded = {
            s: answer(s, [_strip(r) for r in inputs[s]], resolvers) for s in SURFACES
        }
    gates = gate_counts(recorded["resolve"])
    if not args.allow_worse_gates and (failures := gate_failures(load_gates(), gates)):
        print("\n".join([*failures, "Nothing written. See --allow-worse-gates."]))
        return 1
    for surface, rows in recorded.items():
        _dump(surface, rows)
        print(f"{surface}: {len(rows)} rows")
    GATES.write_text(json.dumps(gates, indent=2) + "\n", encoding="utf-8")
    print(f"gates: {json.dumps(gates)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
