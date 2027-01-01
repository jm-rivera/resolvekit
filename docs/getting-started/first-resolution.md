# First resolution

After this walkthrough you'll be able to:

- Resolve a messy country name to a canonical entity ID.
- Get an ISO 3166-1 alpha-3 code directly from a name string.
- Handle inputs that don't match anything.
- Read the score on a result and understand what it means.
- Clean a whole pandas column in one call.

**You'll need** resolvekit on Python 3.12+ ([install](install.md)); the last step also uses the `pandas` extra. About five minutes.

## Resolve a list of names

Start with a small list that covers the common trouble cases: a missing accent, a Portuguese-language name, a formal full-name, and one that doesn't exist.

```python
import resolvekit as rk

names = ["United States", "Cote dIvoire", "Brasil", "Republic of Korea", "XYZZY"]

for name in names:
    print(name, "->", rk.resolve_id(name))
```

Output:

```
United States -> country/USA
Cote dIvoire -> country/CIV
Brasil -> country/BRA
Republic of Korea -> country/KOR
XYZZY -> None
```

`rk.resolve_id` returns a string entity ID, or `None` when nothing matches. The IDs use the format `domain/Value` — for countries this matches the [Data Commons](https://datacommons.org) DCID convention.

"Brasil" resolves because resolvekit indexes multilingual aliases. "Cote dIvoire" resolves even without the accent. "XYZZY" returns `None` because nothing in the bundled data matches it above the threshold.

!!! note
    `rk.resolve_id` returns `None` for a non-match and raises `AmbiguousResolutionError` when the scores of two entities are too close to choose between them. For `None` in both cases, pass `on_ambiguous="null"`.

## Get a code directly

If you need ISO codes instead of entity IDs, use the `to=` argument:

```python
import resolvekit as rk

print(rk.resolve("Brasil", to="iso3"))
```

```
BRA
```

`rk.resolve(..., to="iso3")` returns the code string, bypassing the result object. It returns `None` when nothing matches, and raises `AmbiguousResolutionError` when the name is ambiguous, as "Congo" is. A match without the code, such as "Africa", raises `OutputMissingError`. Other useful pivots on country data: `"iso2"`, `"name"`, `"flag"`, `"dcid"`.

## Use one output for many calls

Passing `to="iso3"` on every call works, but if your whole script wants ISO codes you can bind the output once with `to()`:

```python
import resolvekit as rk

iso3 = rk.to("iso3")
print(iso3.resolve("Spain"))       # "ESP"
print(iso3.resolve("Brasil"))      # "BRA"
print(iso3.resolve("XYZZY"))       # None
```

Every `iso3.resolve(...)` call returns the ISO 3166-1 alpha-3 code without repeating the `to=` argument. As above, no match gives `None` and an ambiguous name raises. For the result object, call `rk.resolve(...)` without `to=`. `iso3.resolve_id(...)` returns the canonical entity ID.

For a list of available code systems, fallback chains (`rk.to(["iso3", "name"])`), and what happens when an entity lacks the requested code, see [Convert between code systems](../how-to/convert-between-code-systems.md).

## Inspect a result

`rk.resolve_id` and the `to=` shorthand drop the detail. When you want to understand *why* something resolved — or whether to trust it — use `rk.resolve` and look at the result object:

```python
import resolvekit as rk

r = rk.resolve("Brasil")
print(round(r.score, 2))
```

```
0.95
```

Every name that matches as it is stored scores 0.95, and a code scores 0.97. A misspelt or incomplete name scores from 0.75 to 0.92. Anything weaker gives no match.

For a full breakdown, call `.explain()`:

```python
import resolvekit as rk

r = rk.resolve("Brasil")
print(r.explain(verbosity="full").as_text())
```

```
Resolution Scorecard
============================================================
Query: "Brasil"
Normalized: "brasil"
Status: RESOLVED
Entity: country/BRA
Score: 95.0%
Reasons: exact_name_match
Primary Source: exact_name
Pack: geo
Match Tier: exact_name

Match Details:
----------------------------------------
  Sources:
    - exact_name on name (score: 0.950)
      matched "Brasil"
  Why this match:
    - matched name "Brasil" exactly

Trace Events (1):
----------------------------------------
...

Timing:
----------------------------------------
  Total: 0.95ms
```

The scorecard shows the name that matched, the tier of the match, and why. This is the fastest way to debug an unexpected result. Timing numbers vary per run.

The result object also carries convenience shortcuts: `r.iso3`, `r.iso2`, `r.flag`, `r.name`, `r.entity_id`, `r.status`, `r.match_tier`, and `r.is_resolved`.

??? abstract "Under the hood"
    Resolution runs entirely offline. The text is looked up as a code and as a name, then as a misspelt name, and then as the start of a longer name. The first of these that gives an answer wins. No LLM, no network call. [How resolution works](../explanation/how-resolution-works.md) has the details.

## Clean a whole column

The loop above is fine for exploration. For a real dataset, use `rk.bulk`:

```python
import pandas as pd
import resolvekit as rk

series = pd.Series(["United States", "Cote dIvoire", "Brasil", "Republic of Korea", "XYZZY"])
result = rk.bulk(series, to="iso3")
print(result)
```

```
0    USA
1    CIV
2    BRA
3    KOR
4    NaN
dtype: str
```

`rk.bulk` returns a pandas `Series` when given one. Unresolved rows come back as missing values, and one warning counts them by cause and names the texts that were read by correcting the spelling. It deduplicates identical inputs automatically, so large columns with repeated country names resolve each unique value once.

!!! warning "Heads up"
    `rk.bulk` needs the `pandas` extra. If you see `ImportError`, install it with `uv add "resolvekit[pandas]"` (or `pip install "resolvekit[pandas]"`).

## Next

[Configure matching](../how-to/configure-matching.md) to choose exact, full-text, and fuzzy matching for a resolver.

[Evaluate resolution](../evaluation.md) on labelled examples to compare matching settings.

[How resolution works](../explanation/how-resolution-works.md) — the full pipeline from normalization through scoring and the decision model; useful if a result surprises you.

[Scores](../explanation/scores.md) — what the score measures, why it isn't a probability, and when to trust it.

[Clean a DataFrame column](../how-to/clean-a-dataframe-column.md) — practical patterns for null handling, sentinel detection, and attaching multiple output columns to a DataFrame.

[Extract entities from text](../how-to/extract-entities-from-text.md) — use `parse()` / `parse_bulk()` to detect and link every entity mention in free text, with character offsets and a score.

[List entities in a region](../how-to/list-entities-in-a-region.md) — use `Resolver.within()` to walk the geographic containment graph and pull every country (or UN M.49 sub-region) inside a continent or sub-region.
