# How resolution works

*As of v0.1.0.*

Every call to `rk.resolve()` runs the same pipeline: normalize the input, generate candidates from the data, score them, and decide. Understanding each stage lets you reason about why a result came back as it did — and what to adjust when it doesn't.

## The pipeline at a glance

```
input string
    → sentinel check      (junk short-circuit)
    → normalization       (Unicode NFC + casefold + whitespace)
    → candidate generation (exact code, exact name, FTS, fuzzy, typo correction)
    → as_of filter        (hard point-in-time constraint — drops out-of-window candidates)
    → scoring             (feature extraction + confidence score)
    → decision            (threshold + gap check → resolved / ambiguous / no_match)
    → optional pivot      (to="iso3", to="flag", …)
```

No network calls happen at resolution time. The pipeline runs entirely against bundled SQLite data.

If you add a [custom matcher](../how-to/match-with-your-own-function.md), ResolveKit calls your function before this pipeline and combines its answers with the decision. The function may use the network, and results then also depend on what it returns.

## Sentinel check

Before the pipeline runs, the input is tested against a blocklist of known placeholder strings: `"unknown"`, `"n/a"`, `"null"`, `"tbd"`, `"999"`, and similar. These return `no_match` immediately.

```python
import resolvekit as rk

rk.resolve("n/a").status    # no_match
rk.resolve("unknown").status  # no_match
```

The blocklist only tests strings of 20 characters or fewer. Longer inputs always reach the pipeline. Legitimate short codes like `"NA"` (Namibia's ISO 3166-1 alpha-2) are not blocked — the blocklist targets the slash form `"n/a"` specifically.

You can extend or replace the blocklist:

```python
from resolvekit import Resolver, SentinelBlocklist

r = Resolver.auto(sentinel_blocklist=SentinelBlocklist(extra={"lorem"}))
```

Or disable it entirely with `sentinel_blocklist=None`.

## Normalization

Inputs that survive the sentinel check are normalized before any lookup:

1. Unicode NFC composition (so `é` and `e + combining acute` match the same entry)
2. Unicode casefolding (more thorough than `.lower()` — handles ß → ss and similar)
3. Whitespace collapse (runs of whitespace become a single space, leading/trailing stripped)

The normalized form is what gets compared against the data. The original text is preserved in `result.query_text`; the normalized form appears in `result.explain().normalized_text`.

## Candidate generation

The pipeline runs several sources in order and merges the results before scoring. Sources are ordered by cost and specificity: cheap exact lookups run first; fuzzy and typo-correction sources run after.

**exact_code** — looks up the input against every registered code system (ISO 3166 alpha-2, alpha-3, DCID, Wikidata ID, and many others). A match here is near-certain. `"DEU"`, `"DE"`, and `"country/DEU"` all hit this path for Germany.

**exact_name** — checks the normalized input against canonical names and all registered aliases. `"United States"`, `"Estados Unidos"`, and `"Vereinigte Staaten"` all resolve via this path.

**FTS (full-text search)** — runs a SQLite FTS5 query over the name index. Handles partial matches and alternate word orders. It looks for the words as typed, so a match found here is not a spelling correction, even when a stored name is only a letter or two away. `"Mali Republic"` and `"Guinea Bissau"` (stored with a hyphen) resolve here.

**Fuzzy (rapidfuzz)** — computes edit-distance similarity between the query and candidate names. Catches close variants.

**SymSpell typo correction** — generates spelling corrections for the input before re-running exact and name lookups. `"Germny"` → corrected to `"germany"` → matches the name of `country/DEU`. The result and the candidate report the tier `fuzzy` and set `is_spelling_correction=True`, because the text as typed is not a name of the entity. When several packs answer the same query, a corrected match ranks level with a full-text match in every pack, and below a code, name or acronym match. The more confident of two level matches comes first, and the result is `ambiguous` when their confidences are close.

The SymSpell index is built lazily: it is constructed the first time a query reaches the fuzzy tier, not during `Resolver` construction. On installs with the remote data tiers (admin2–admin5, cities), the 706k-term dictionary takes ~6 seconds to build. By default, `Resolver` construction starts a background thread that pre-builds the index so this cost does not land on a query. For the bundled data, that thread pauses between small steps to let queries run, until a query needs the index. Call [`rk.warm()`](../reference/api.md#warm) or [`Resolver.warm()`](../reference/resolver.md#resolverwarm) to build all indexes synchronously before processing begins. Pass `warm=False` to any constructor to keep the original fully-lazy behavior.

When an exact-code or exact-name hit is found, the pipeline stops generating candidates — there's no point running fuzzy after a certain match.

## Point-in-time filter (as_of)

When `context=ResolutionContext(as_of=<date>)` is passed, candidates outside their `[valid_from, valid_until)` existence window are dropped before scoring. This is a hard filter, not a score penalty — a dropped candidate never influences the result.

```python
from datetime import date
from resolvekit import Resolver, ResolutionContext

r = Resolver.auto()

r.resolve("South Sudan", context=ResolutionContext(as_of=date(2000, 1, 1))).status
# ResolutionStatus.no_match   (South Sudan did not exist until 2011)

r.resolve("South Sudan", context=ResolutionContext(as_of=date(2020, 1, 1))).entity_id
# 'country/SSD'
```

With no `as_of` the filter is a no-op — all candidates pass regardless of their existence window. Coverage is curated for known-clear cases: new states (South Sudan, Montenegro, Timor-Leste) and dissolved ones (Czechoslovakia, Yugoslavia, Netherlands Antilles).

!!! note
    `as_of` also exists directly on `within()`, `members_of()`, `related()`, and `is_member()`, where it filters the returned relationships by the same window logic.

## Scoring

Each candidate gets a feature vector, then a confidence score in `[0, 1]`.

Features include: whether there was an exact code or name hit, edit-distance similarity, query length, candidate prominence (a pre-computed relevance weight in the data), retrieval rank, and others. The scorer combines these into a raw score and then applies calibration to produce the final confidence.

Calibration puts different kinds of match on one scale. For geographic data it is fitted on labelled examples. The result is a score. It has [not been validated as a probability](confidence.md). You'll see approximately:

| Match tier | Typical confidence |
|---|---|
| `exact_code` | ~0.96 |
| `exact_name` | ~0.93 |
| `fts` (accent-stripped or partial) | ~0.84 |
| `fuzzy` | varies; often 0.70–0.88 |

These aren't guarantees — the scorer weights multiple features — but the ordering is stable: code matches score higher than name matches, which score higher than fuzzy matches.

!!! info "Why"
    We calibrate confidence rather than leaving it as raw similarity so that scores for different query types can be compared. A raw rapidfuzz score of `0.90` for a three-character query is much weaker evidence than `0.90` for a fifteen-character query; calibration accounts for this.

## Decision

After scoring, a match must pass three checks:

1. **Threshold** — the top candidate's confidence must be at or above the per-pack threshold (~0.70 for bundled packs). Below this, the result is `no_match`, with the near-miss confidence attached so you can distinguish a genuine miss from a bad input.

2. **Gap** — when two or more candidates score above the threshold, they must be separated by a minimum confidence gap for the top one to be declared the winner. If the gap is too small, the result is `ambiguous`.

3. **Typed length** — a match that rests on a spelling correction needs enough typed text. One wrong letter needs at least five letters, and two need at least nine. Swapping two neighbouring letters counts as one, and a missing or extra accent as none. The length is the number of letters in the normalized text, including combining marks such as Hindi vowel signs, without spaces, digits or punctuation. Text that only lacks letters of the corrected name, or is the start of a name, is accepted at any length. `"Taiw"` and `"Swed"` are examples.

A correction that fails the third check is never the answer, but it still competes. If it would have won, the result is `no_match` with the reason `weak_spelling_correction`, and it stays first in `result.candidates`. If it ties with an acceptable candidate, the result is `ambiguous` and lists the acceptable candidate first. This holds within a pack and across packs. An exact match in another pack still wins.

The same checks apply to every pack, including custom data. `snap()` and `suggest()` do not apply the third one, and `parse(correct_spelling=True)` has stricter limits of its own.

When no pack finds a match, the result comes from the pack with the most confident candidate, with that pack's reason. If no candidate has a confidence, a specific reason such as `filtered_by_constraint` comes before `no_candidates`.

The three outcomes map directly to `result.status`:

- `resolved` — one clear winner above threshold with sufficient gap
- `ambiguous` — multiple candidates above threshold, gap too small
- `no_match` — no candidate above threshold, a correction of text that is too short, or sentinel blocked

```python
import resolvekit as rk

# Resolved: single clear winner
rk.resolve("Germany").status       # resolved
rk.resolve("Germany").match_tier   # exact_name  ("Germany" is a name, not a code)
rk.resolve("Germany").confidence   # ≈ 0.93

# Ambiguous: two Congos, similar confidence
rk.resolve("Congo").status         # ambiguous
rk.resolve("Congo").is_ambiguous   # True

# No match: unknown input
rk.resolve("zzznotacountry").status  # no_match

# No match: two wrong letters in eight
result = rk.resolve("Belatrsu")
result.reasons                     # (ReasonCode.WEAK_SPELLING_CORRECTION,)
result.candidates[0].entity_id     # country/BLR
```

## Prominence-based tiebreaking

*Added in v0.1.3.*

When two candidates have similar feature scores, a prominence difference in the data can tip the decision toward resolved. "Paris" without context would otherwise tie or produce ambiguity between Paris, France and Paris, Texas; with the remote geo data loaded (admin1 through cities), the city-level prominence score — derived from Data Commons population counts — gives Paris, France a gap wide enough to resolve cleanly.

This only affects cases where one candidate is substantially more prominent than the rest. Genuinely evenly-matched names — "Congo" (two countries of similar size), "Springfield" (many US cities with no dominant one) — stay `AMBIGUOUS` regardless. The behavior is:

- **Dominant entity beats obscure peers** — bare "Paris" resolves to Paris, France with remote geo data; bare "Sudan" resolves to the country, not Sudan, Texas (even with bundled data).
- **Genuinely ambiguous names stay `AMBIGUOUS`** — prominence doesn't force a wrong answer; it only resolves when the gap is real.

!!! note
    Prominence-based resolution of city names like "Paris" requires the remote geo data packs (`rk.download("geo.cities")`). Country-level prominence is part of the bundled data.

## The explain() scorecard

`result.explain(verbosity="full")` returns a `Scorecard` you can render as text. It shows the normalized query, the match tier, confidence, reason codes, and which sources contributed:

```python
import resolvekit as rk

result = rk.resolve("United States")
scorecard = result.explain(verbosity="full")
print(scorecard.as_text())
```

```
Resolution Scorecard
============================================================
Query: "United States"
Normalized: "united states"
Status: RESOLVED
Entity: country/USA
Confidence: 93.3%
Reasons: exact_name_match
Pack: geo
Match Tier: exact_name

Match Details:
----------------------------------------
  Primary Source: geo_exact_name
  Sources:
    - geo_exact_name on name.canonical (score: 1.000)
      matched "united states"
    - geo_fuzzy on fuzzy (score: 1.000)
      matched "united states"
  Key Features:
    query_len: 13
    exact_name_hit: Yes
    fuzzy_edit_sim: 1.000
    ...
  Why this match:
    - matched canonical name exactly
    - very close edit-distance match
```

`"United States"` resolves at 93.3% via `exact_name` rather than ~96% via `exact_code` because the input was matched against the canonical name index, not a code. The score is high but not as high as submitting `"USA"` directly.

Verbosity levels are `"minimal"` (status + entity_id + confidence), `"standard"` (adds sources, features, and alternatives), and `"full"` (adds trace events and timing).

## Why results are deterministic

Resolution produces the same output for the same input, every time, without a network call. The pipeline is:

- **Fixed data** — resolution runs against bundled SQLite files that don't change unless you explicitly download an update.
- **No LLM** — there's no language model in the pipeline. Candidate generation is exact lookup + edit-distance arithmetic; scoring is a calibrated linear model over a fixed feature set.
- **No stochastic components** — rapidfuzz and SymSpell are deterministic; SQLite FTS5 returns results in a stable order.

This makes resolvekit suitable for reproducible pipelines: the same CSV processed today and next month produces identical entity IDs as long as the data version doesn't change. The data version is available at `rk.default().info.data_version`.

??? abstract "Under the hood"
    The pipeline is implemented in `resolvekit.core.engine`. `PipelineRunner` orchestrates candidate generation, constraint application, feature extraction, and scoring. `ThresholdDecisionPolicy` implements the threshold + gap decision. The scorer gives each pack's candidates a score. For geographic data, coefficients fitted on labelled resolution outcomes put it on its final scale.

    The multi-pack `Resolver` (returned by `Resolver.auto()`) runs each domain pack's pipeline independently and merges results before returning. For a query like `"Germany"`, the geo pack resolves it and the org pack finds no match; the geo result wins.

## parse() and the same pipeline

`rk.parse()` is a separate entry point that runs this same linking pipeline once per entity span detected in free text, returning a confidence score and character offsets for each match. See [Extract entities from text](../how-to/extract-entities-from-text.md) for usage.

## Next

[Confidence and ambiguity](confidence.md) — how to interpret the confidence score and handle the `ambiguous` case in pipelines that need a single answer.

[Entities and modules](entities-and-modules.md) — what an `EntityRecord` contains and how bundled versus remote modules differ.
