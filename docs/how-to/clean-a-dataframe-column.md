# How to clean a country column in a DataFrame

Turn a messy country column into canonical ISO codes or entity IDs in one call. Polars works identically — swap `pd.Series` for `pl.Series` and the rest is the same.

## Before you start

- `uv add 'resolvekit[pandas]'` / `pip install 'resolvekit[pandas]'` (or `resolvekit[polars]` for Polars)
- Bundled geo data ships in the wheel — no download needed for country-level resolution

## The result

Given this input:

| # | country        |
|---|----------------|
| 0 | United States  |
| 1 | Cote dIvoire   |
| 2 | Brasil         |
| 3 | Germany        |
| 4 | n/a            |

`rk.bulk` produces:

| # | country        | iso3 |
|---|----------------|------|
| 0 | United States  | USA  |
| 1 | Cote dIvoire   | CIV  |
| 2 | Brasil         | BRA  |
| 3 | Germany        | DEU  |
| 4 | n/a            | NaN  |

`n/a` hits the sentinel blocklist and returns `None` without touching the resolution pipeline. `Brasil` is a stored Portuguese name, so it matches exactly. `Cote dIvoire` lacks its accent and apostrophe, and resolves through fuzzy matching.

## The recipe

```python
import pandas as pd
import resolvekit as rk

df = pd.DataFrame({
    "country": ["United States", "Cote dIvoire", "Brasil", "Germany", "n/a"]
})

df["iso3"] = rk.bulk(df["country"], to="iso3")
```

`to="iso3"` returns a `pd.Series` in the same order as the input, with a missing value for any row that didn't resolve. The column has the text dtype of your pandas version, `str` from pandas 3 and `string` before, also when no row resolved. The missing values are NaN or `pandas.NA`, so test them with `isna()`. For lists and other shapes they are `None`. Other valid pivots: `"iso2"`, `"name"`, `"flag"`, `"dcid"`, `"aliases"`.

## Call it on the column

The same resolution is a method of the column. `resolve()` of `.resolvekit` takes the arguments of `rk.bulk()` and gives the same values and warnings:

```python
import pandas as pd
import resolvekit as rk

df["iso3"] = df["country"].resolvekit.resolve("iso3")
```

In Polars it is a method of a Series, and of an expression, so it also works on a `LazyFrame`:

```python
import polars as pl
import resolvekit.polars

frame = pl.DataFrame({"country": ["United States", "Brasil"]})
frame = frame.with_columns(iso3=pl.col("country").resolvekit.resolve("iso3"))
```

Name the new column, as `iso3=` does here. Without a name, the codes replace the column that they come from.

`resolver=` takes a resolver of your own. Without `to`, the method of a Series returns the `BulkResult` of the column, as in [Inspect failures](#inspect-failures). An expression always needs `to`, and gives text.

### Add several columns at once

`add_columns()` works on a pandas or Polars DataFrame. It resolves the column once, and returns the frame with a new column for each output:

```python
df = df.resolvekit.add_columns("country", {"code": "iso3", "label": "name"})
```

The mapping has the new names on the left and the outputs on the right. A list on the right is a fallback, as in `rk.bulk()`. For one output, its name is enough: `df.resolvekit.add_columns("country", "iso2")`. That form raises an error if the frame already has the column, and a mapping replaces it. If the columns are a pandas `MultiIndex`, a name that stands for a group of columns raises an error.

Five more outputs describe the match, so that you can check the column without resolving it again:

```python
df = df.resolvekit.add_columns(
    "country",
    {"code": "iso3", "entity": "entity_id", "status": "status", "tier": "match_tier"},
)
to_check = df[df["status"] == "ambiguous"]
```

| Output | Value |
| --- | --- |
| `"entity_id"` | the ID of the entity |
| `"status"` | `"resolved"`, `"ambiguous"`, `"no_match"` or `"error"`, in every row |
| `"score"` | the score of the match |
| `"match_tier"` | the kind of match, such as `"exact_name"` or `"fuzzy"` |
| `"is_spelling_correction"` | whether the spelling was corrected |

All but `"status"` are missing in a row that gives no entity, and `fill_value` does not fill them. A code found with `from_system=` has no `"score"`, unless [`Corrections`](reconcile-a-column-with-review.md) or a capability with `overrides_stored` gave the answer. With `on_ambiguous="best"` they describe the first candidate, and the status stays `"ambiguous"`. A row without text has the status `"no_match"`. To leave such rows out, filter on the column that you resolved. If the loaded data has a code or attribute with one of these names, you get that. They cannot be part of a fallback list, and `rk.bulk(to=)` does not take them. For a list of entity IDs, use `[row.entity_id for row in rk.bulk(values)]`.

It takes the policies, `context=` and `resolver=` too. A `LazyFrame` has no `add_columns()`, so use the expression there.

### Get the accessor

`import resolvekit` adds `.resolvekit` to pandas and Polars if they are already imported. If you get an error such as `'Series' object has no attribute 'resolvekit'`, the library was imported later. Import `resolvekit.pandas` or `resolvekit.polars`, which adds it whatever the order:

```python
import resolvekit.pandas
import resolvekit.polars
```

A linter can remove these imports from a file that uses only the accessor, because they look unused. Add `# noqa: F401` to keep them.

Type checkers do not know `.resolvekit`, so use `rk.bulk()` in code that you check.

## Use `bulk`, not `apply`

Avoid `.apply` for country columns:

```python
# ✅ Deduplicates automatically — resolves each unique value once
df["iso3"] = rk.bulk(df["country"], to="iso3")

# ❌ Resolves every row, including duplicates
df["iso3"] = df["country"].apply(lambda x: rk.resolve_id(x, on_ambiguous="null"))
```

Survey and donor datasets repeat the same country names thousands of times. `bulk` deduplicates before resolving: 100 000 rows with 20 unique countries costs about the same as resolving those 20 countries once. The speedup scales with repetition in your column — the higher the row-to-unique ratio, the more work `bulk` eliminates versus row-by-row `apply`.

The `apply` path also returns entity IDs (`country/USA`), not code values, which means you'd need a separate pivot step anyway.

## Handle unresolved rows

Rows without a value get `None`, and one warning says how many there are and why:

```text
ResolvekitWarning: to='iso3' of column 'country' gives no value for these:
  1 row without a match: 'n/a'.
Check how these were read:
  1 row with a spelling correction: 'Cote dIvoire' read as Côte d'Ivoire.
bulk() without to= gives the result of each row. To accept rows without a value, pass on_no_match="null".
```

The same warning counts values that were read as codes when the column also holds other values, and numbers in every column. A column of departments gives Croatia for "HR" and Italy for "IT", and a column of ages gives Algeria for 12. If the column does hold codes, [name their system](convert-between-code-systems.md) with `from_system=`.

The warning gives the name of the Series. A list, or a Series without a name, is not named.

Each cause has its own policy: `on_no_match`, `on_ambiguous`, `on_no_value` (a match without the code) and `on_error`. Pass `"null"` for a cause that you accept, and it is no longer counted. Empty cells are never counted.

Use `fill_value` to write a string in every row without a value. Empty cells keep `None`:

```python
df["iso3"] = rk.bulk(df["country"], to="iso3", fill_value="???")
# n/a -> "???" instead of None
```

Any string works, and the warning still counts the filled rows. `on_no_match="raise"` raises `ResolutionError` on the first miss — useful when your input is supposed to be clean.

## Handle ambiguous names

Some names match multiple entities. `Congo` is a name of both the Democratic Republic of the Congo and the Republic of the Congo. The default `on_ambiguous="warn"` returns `None` for these rows and counts them in the warning. Use `"best"` to take the top-ranked candidate:

```python
df["iso3"] = rk.bulk(df["country"], to="iso3", on_ambiguous="best")
# Congo -> "COD" (Democratic Republic of the Congo)
```

Use `"raise"` to surface them as `AmbiguousResolutionError` during a data-quality pass.

## Regions in the column

A region matches, but has no country code. With `to="iso3"`, "Melanesia" and "Polynesia" give `None`, and the warning counts them as rows that matched without `iso3`.

England, Scotland, Wales and Northern Ireland have no ISO code either. The country of such a part is in `country_code` of its record: `rk.entity("Scotland").country_code` is `'GB'`.

"Micronesia" is the exception. It is a common name of the country and also the name of a UN M.49 region, and it always gives the country, FSM. In a table of regions, that code is wrong. Limit the column to regions with `context=`:

```python
regions = ["Melanesia", "Micronesia", "Polynesia"]

rk.bulk(regions, to="iso3", on_no_value="null")
# [None, 'FSM', None]

rows = rk.bulk(regions, context={"entity_types": ["geo.subregion"]})
[row.entity_id for row in rows]
# ['m49/054', 'm49/057', 'm49/061']
```

In a column that has both countries and regions, check the rows with "Micronesia" yourself.

## Accept only exact matches

By default a column also accepts full-text matches and corrected typos. When a wrong code costs more than a gap, set `min_tier="exact"` to accept only codes and names, including aliases:

```python
names = ["France", "Frnace", "Mali Republic"]

rk.bulk(names, to="iso3")
# ['FRA', 'FRA', 'MLI']

rk.bulk(names, to="iso3", min_tier="exact")
# ['FRA', None, None]
```

`min_tier="acronym"` also accepts acronym matches, and `min_tier="fts"` adds full-text matches such as `Mali Republic`. A corrected typo never qualifies. The dropped rows follow `on_no_match`. They list no candidates below the tier, so run them again without `min_tier` to see what they would have matched.

With `min_tier="exact"`, an abbreviation of a national agency of up to three letters, such as `"KFW"`, gives `None` unless the context names the donor country, for example `context={"country": "DE"}`. Without `min_tier`, `"KFW"` gives KfW by full-text search.

## Cells that hold more than a country

A cell such as "DRC (Goma)" is not a name, so it gives no match. `parse_bulk()` finds the names inside a cell. This recipe reads the rows without a match, and accepts a row only if it mentions exactly one country:

```python
import pandas as pd
import resolvekit as rk

df = pd.DataFrame(
    {"area": ["Kenya", "DRC (Goma)", "Syria - NW", "Kenya / Uganda", "Congo / Niger", "Goma"]}
)
df = df.resolvekit.add_columns("area", {"iso3": "iso3", "status": "status"})

rest = df.loc[df["status"] == "no_match", "area"]
found = {}
for mention in rk.parse_bulk(rest, to="iso3"):
    if mention.entity_type == "geo.country" or mention.status == "ambiguous":
        found.setdefault(mention.row_idx, set()).add(mention.output)
for position, codes in found.items():
    if len(codes) == 1:
        df.loc[rest.index[position], "iso3"] = codes.pop()

df["iso3"].tolist()
# ['KEN', 'COD', 'SYR', None, None, None]
```

"Kenya / Uganda" has two countries. "Congo / Niger" has an ambiguous name, whose output is `None`, so the row also counts as two. `row_idx` is the position of the row in `rest`, counted from 0. The index of `df` must have no repeated labels.

Check the accepted rows, which are `df.loc[rest.index].dropna(subset=["iso3"])`. The recipe also accepts a longer name that holds the name of a country: "Niger Delta" gives Niger, and "Bank of Kenya" gives Kenya. A second country that is misspelt is not found, so "Mali; Nigr" gives Mali.

## Inspect failures

`to="iso3"` gives you codes directly but hides per-row detail. Pass `to=None` to get a `BulkResult` with full diagnostics:

```python
result = rk.bulk(df["country"], to=None)
# <BulkResult total=5 resolved=4 no_match=1 ambiguous=0 error=0 corrected=1 kind='pandas'>

summary = result.summary()
# ResolutionSummary(total=5, resolved=4, ambiguous=0, no_match=1, error=0, blank=0, ignored=0, corrected=1)

detail = result.unnest()
# pd.DataFrame with the index of df and the columns:
# status, entity_id, score, pack_id, query_text, match_tier, is_spelling_correction,
# match_reason
```

`blank` counts the rows without text, and `ignored` the texts that [`Corrections`](reconcile-a-column-with-review.md) ignores. They are not part of `no_match`. In the frame of `unnest()`, a blank row has the status `no_match` and no `query_text`, so this counts the other rows without a match:

```python
asked = detail[detail["query_text"].notna()]
print((asked["status"] == "no_match").sum())  # 1
```

`corrected` counts the resolved rows whose spelling was corrected, which are part of `resolved`.

`result.failures` gives a sub-result with the rows that were not resolved, so you can inspect or re-attempt just the misses. It leaves out blank rows and ignored texts.

To count the matches that have no code, compare the column with the entities:

```python
iso3 = result.to("iso3", on_no_value="null")
without_code = (detail["entity_id"].notna() & iso3.isna()).sum()
```

When you have looked at the result, `to` reads the column from it without resolving again:

```python
df["iso3"] = result.to("iso3")
```

### Limit the time spent

`timeout=` sets a budget in seconds for the whole column. Rows not reached in time are errors, so combine it with `on_error="warn"` to get the rows that were. A warning counts the others and names some of them:

```python
iso3 = rk.bulk(df["country"], to="iso3", timeout=30, on_error="warn")
```

With `on_error="null"` the unfinished rows are `None` without a warning, like a row with no match. With `to=None`, each unfinished row in `.source` has the reason `timeout`. In a polars expression the budget applies to each batch that Polars passes in: the whole column, or one group in a grouped or windowed expression.

### Control per-row errors with `on_error`

`on_error` governs what happens when an individual row has invalid input, times out or fails during resolution:

| value | behaviour |
|-------|-----------|
| `"raise"` (default) | propagate the exception |
| `"warn"` | return `None` for that row and count it in the warning |
| `"null"` | return `None` for that row |
| `"keep"` | return the original input value |

```python
# Silently drop failed rows instead of raising
df["iso3"] = df["country"].resolvekit.resolve("iso3", on_error="null")
```

A missing match follows `on_no_match`. Polars expressions use a String output column, so `"keep"` represents a retained non-string input as text there.

## Per-row context

*Added in v0.1.3.*

Pass a column as a context value to resolve each row under its own constraint. A common use: you have a city column and an ISO country column, and you want each city resolved against its own country rather than globally. The column is a Series or a NumPy array. A list is one value for every row, as in `resolve()`.

```python
import pandas as pd
import resolvekit as rk

df = pd.DataFrame({
    "city":    ["Lyon", "Marseille", "Munich", "Hamburg"],
    "country": ["FR",   "FR",        "DE",     "DE"],
})

df["city_id"] = rk.bulk(
    df["city"],
    context={"country": df["country"]},   # per-row country constraint
    to=None,
).unnest()["entity_id"]
```

!!! warning "Heads up"
    City-level resolution requires the remote geo data packs. The default resolver holds the bundled packs only, so city names return `None`. Call `rk.download("geo.cities")` once, open `Resolver.from_modules(module_ids=["geo.countries", "geo.cities"])`, and call `bulk()` on that resolver.

The accessor of a Series takes the same context:

```python
df["city_id"] = (
    df["city"]
    .resolvekit.resolve(context={"country": df["country"]})
    .unnest()["entity_id"]
)
```

A context value can be a pandas `Series`, a polars `Series` or a NumPy array of the same length as the input values. A `list` is one value for every row. Rows are paired by position. If the values and the context are both pandas `Series` and their indexes differ, `bulk()` raises `ValueError`. Take both from the same frame, or pass the context column as `.to_numpy()` if the positions already match.

A blank text or a missing value in the context column gives its row no constraint. In a column of `entity_types` or `parent_ids`, a cell can be one text, such as `"geo.city"`, or a list. A text that names no country, such as "Multilateral", is an error of its row. By default `bulk()` raises `ValueError` with the position of the row. `on_error="null"` keeps the other rows and gives this one no value, with the reason `invalid_context`. To resolve such rows without a constraint, blank the text first:

```python
donor = df["donor"].mask(df["donor"] == "Multilateral")
df["agency_id"] = rk.bulk(df["agency"], context={"country": donor}).unnest()["entity_id"]
```

**Deduplication still applies.** The work is deduplicated on unique `(text, context)` pairs, so a 50k-row frame with 4 distinct country codes and 200 city names costs roughly 200 unique lookups, not 50 000.

## Input code systems

If your column already contains ISO 2-letter codes, skip fuzzy matching entirely:

```python
df["iso3"] = rk.bulk(df["iso2_col"], to="iso3", from_system="iso2")
# "US" -> "USA", "DE" -> "DEU", "FR" -> "FRA"
```

Common `from_system` values: `"iso2"`, `"iso3"`, `"iso_numeric"`, `"dcid"`, `"wikidata"`. Any code system the loaded packs carry works — run `rk.default().code_systems()` for the full list.

## Next

- [**`bulk` reference**](../reference/api.md) — full parameter list, output shapes, and `BulkResult` API.
- [**Refine resolution with context**](refine-resolution-with-context.md) — the full context key vocabulary, country name resolution, and point-in-time filtering.
- [**Handle ambiguous matches**](handle-ambiguous-matches.md) — inspect candidates, override with context, and decide a tiebreak policy.
- [**Convert between code systems**](convert-between-code-systems.md) — pivot between ISO 2, ISO 3, numeric, DCID, Wikidata, and other code systems.
- [**Extract entities from free text**](extract-entities-from-text.md) — when your column contains running text rather than clean country names, use `parse()`/`parse_bulk()` to detect and link every entity mention with character offsets.
