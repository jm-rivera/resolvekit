# How to reconcile a column with a human-in-the-loop review

Write the values that ResolveKit cannot decide alone to a CSV, let a person fill in the answers, and open a resolver that follows them. The CSV is the only file. [`Corrections`](../reference/api.md#corrections) reads it, and it can be used again for later data.

## Before you start

- Bundled geo data ships in the wheel, so country-level resolution needs no download.
- pandas is optional. The steps work on a plain `list`. With a `pd.Series` or `pl.Series`, the output keeps that shape.
- This guide assumes you've seen [`bulk`](clean-a-dataframe-column.md). Reconciliation is `bulk` plus a review step for the rows `bulk` can't decide alone.

## The result

The column holds an exact name (`France`), a name shared by two countries (`Congo`), a typo (`Frnace`), and a place that is not in the data (`Atlantis`). After one review pass:

| # | country  | iso3 |
|---|----------|------|
| 0 | France   | FRA  |
| 1 | Congo    | COG  |
| 2 | Congo    | COG  |
| 3 | Frnace   | FRA  |
| 4 | Atlantis | NaN  |
| 5 | France   | FRA  |

A reviewer chose the Republic of the Congo for `Congo`, accepted France for `Frnace`, and marked `Atlantis` as no entity.

## Steps

### 1. Resolve the column

Call `bulk` without `to` to get a [`BulkResult`](../reference/api.md#bulkresult) instead of a finished column:

```python
import resolvekit as rk

country = ["France", "Congo", "Congo", "Frnace", "Atlantis", "France"]

result = rk.bulk(country)
result.summary()
# ResolutionSummary(total=6, resolved=3, ambiguous=2, no_match=1, error=0, blank=0, ignored=0, corrected=1)
```

Three rows resolved, but only the two `France` rows matched a name as typed. `Frnace` is a spelling correction, and `Atlantis` has no match.

### 2. Export the values that need a decision

`to_review` writes one row for each distinct value that is ambiguous, has no match, or resolved without an exact match:

```python
result.to_review("review.csv")
```

```csv
value,status,match_tier,match_reason,cand_1_id,cand_1_name,cand_1_score,cand_2_id,cand_2_name,cand_2_score,cand_3_id,cand_3_name,cand_3_score,chosen,note
Congo,ambiguous,,,country/COD,Democratic Republic of the Congo,0.9409,country/COG,Republic of the Congo,0.9343,,,,,
Frnace,resolved,fuzzy,,country/FRA,France,0.9415,,,,,,,,
Atlantis,no_match,,partial_name,country/FRO,Faroe Islands,0.7428,country/BMU,Bermuda,0.6727,groups/NATO,North Atlantic Treaty Organization,0.5894,,
```

`match_tier` says how a resolved value was matched, and its first candidate is the current match. A value with no match lists the closest names, and `match_reason` says why the first one was refused. For an ambiguous value, candidates that cannot be the answer, such as one whose name holds more words than the text, come after the others whatever their score. See [score and match tiers](../explanation/scores.md). `France` is not in the file, because it matched a name exactly. If no value needs a decision, the file holds only the header.

If several candidates have the same name, their country, parent or type follows in brackets, such as `Ministry of Health (Azerbaijan)`.

Use records with IDs of your own. `from_records()` without `id=` numbers the records in their order, so an answer can point to another record once you add or move one. `to_review` warns about it.

The file opens in Excel with its accents. Save it there as "CSV UTF-8". `from_csv` reads commas, semicolons and tabs between the columns, and raises `ValueError` for a file that is not UTF-8. To read it with Python's `csv` module, use `encoding="utf-8-sig"`. A spreadsheet runs a cell that starts with `=`, `+`, `-` or `@` as a formula, so `to_review` writes an apostrophe before it. `from_csv` and `to_review` remove the apostrophe when they read the file. Columns that you add are left as they are.

### 3. Fill in the `chosen` column

Edit `review.csv` in a spreadsheet or text editor. Put an entity ID in the `chosen` column for each value, or the word `IGNORE` if the value names no entity. To accept the current match, copy `cand_1_id`:

```csv
value,status,...,chosen,note
Congo,ambiguous,...,country/COG,picked Republic of the Congo
Frnace,resolved,...,country/FRA,typo
Atlantis,no_match,...,IGNORE,not a real place
```

The `chosen` value is an entity ID (`country/COG`), not a code like `COG`. The same answers then work for any output, such as `iso3` or `dcid`. `result.explain()` shows the `note`. Rows without a choice are skipped, so a half-filled file works too. `from_csv` warns if such a row has a note or text in a column that you added, because the answer may be in the wrong cell.

### 4. Open a resolver with the answers

```python
from resolvekit import Resolver
from resolvekit.capabilities import Corrections

corrections = Corrections.from_csv("review.csv")
resolver = Resolver.auto(capabilities=[corrections])

resolver.bulk(country, to="iso3")
# ['FRA', 'COG', 'COG', 'FRA', None, 'FRA']
```

An answer wins over the stored names, over the built-in matching and over other capabilities. A [reranker](rerank-candidates.md) is not asked about it. `resolve()`, `bulk()` and `group_of()` all follow it. `snap()` and `suggest()` do not use the answers. A value that is not in the file is resolved as usual. A value marked `IGNORE` gives `None`, is not counted in the warning, and does not get the `fill_value`.

The pandas and Polars accessors take the resolver as an argument:

```python
import pandas as pd
import resolvekit.pandas  # noqa: F401  (adds .resolvekit to pandas)

df = pd.DataFrame({"country": country})
df["iso3"] = df["country"].resolvekit.resolve("iso3", resolver=resolver)
df["iso3"].tolist()
# ['FRA', 'COG', 'COG', 'FRA', None, 'FRA']
```

To mark the answers of a person in a published table, call `bulk()` without `to=`. Their `match_reason` is `capability_match`, and `capability_rejected` for a value marked `IGNORE`. Answers from the `match()` of your own capability have the same reasons:

```python
detail = resolver.bulk(country).unnest()
[(row["query_text"], row["match_reason"]) for row in detail]
```

To use the answers in the module functions too, make the resolver the default one for a block with `rk.override(resolver)`.

### 5. Keep the file for the next extract

Write the undecided values of the next extract to the same file:

```python
resolver.bulk(new_country_column).to_review("review.csv")
```

Rows with a choice, a note, or text in a column that you added stay, and new values are added below them. Rows that nobody filled in are replaced.

`match_reason` points out the answers that newer data makes doubtful:

- `capability_unknown_entity`: the loaded data does not have the ID in `chosen`. Such a file opens only with `strict=False`. The row then lists the closest candidates in the new data, and keeps the entity that you chose with its old name.
- `capability_unknown_entity` followed by two names: the ID in `chosen` belongs to an entity that no longer has the name in the file. Someone may have given the ID to another entity, or renamed this one. The resolver warns about it when it opens, and still follows the answer. The row lists what matching finds now, with the entity that you chose under its old name. Choose the entity again, or write the new name in its `cand_` cell to keep the answer.
- `capability_rejected` beside `IGNORE`, followed by your note if there is one: the value has become a stored name or code, and `cand_1_id` is its entity. Write that ID in `chosen`, or empty `match_reason` to keep `IGNORE`. The value is not pointed out again while the file lists that entity as a candidate. A code asked with `from_system` is not checked.

In a row without an answer, it gives the reason that refused the first candidate: `partial_name`, `weak_spelling_correction`, `other_number` or `other_direction`. [How resolution works](../explanation/how-resolution-works.md#decision) explains them.

A row is checked if its `value` is written exactly as in the data. Once the ID in `chosen` applies, `match_reason` becomes empty.

A resolver reads the file when it opens, so open a new one after the file changes. If the path holds a CSV without the columns `value` and `chosen`, `to_review` raises `ValueError` and leaves the file as it is.

## Give one text different answers

When `bulk` gets a context, such as a country for each row, `to_review` adds a column for each part of it and writes one row for each distinct value and context:

```python
import pandas as pd

agencies = Resolver.auto(domains=["org"])
rows = agencies.bulk(
    ["Ministry of Health", "Ministry of Health"],
    context={"country": pd.Series(["KE", "FR"])},
)
rows.to_review("agencies.csv")
```

```csv
value,context.country,status,...,chosen,note
Ministry of Health,KE,ambiguous,...,,
Ministry of Health,FR,ambiguous,...,,
```

An answer applies to the calls that have at least the context of its row. Empty a context cell to use the answer for every value of it. When several rows apply, the one with the most context wins. If two of them have as much context and disagree, the result is an error that names both rows.

`context.as_of` is written only for a value that has another result on another date. A call with `from_system=` adds the column `from_system`.

The context of a row never changes the filters of a call. If the call excludes the chosen entity, the result is no match, and the value stays in the review file with the `match_reason` `filtered_by_constraint`. If the value names only records that are not valid on the date in `as_of`, their dates follow.

`group_of()` and `Group.contains()` read a text without its date, so they use only the rows without a context.

## Send fewer values to review

Pass `min_tier` to `to_review`:

| `min_tier` | Left out of the file |
|---|---|
| `"exact"` (default) | codes and names |
| `"acronym"` | codes, names, and acronyms |
| `"fts"` | codes, names, acronyms, and full-text matches |
| `None` | every resolved value, including spelling corrections, except suggestions |

The names mean the same as in [`resolve`](../reference/api.md#resolve). Values that a person has decided are left out at every setting. Suggestions come from [your own capability](write-your-own-capability.md) and always go to review, with the `match_tier` `suggested`. If such a capability rejected the value, `match_reason` holds `capability_rejected` and the reason that it gave.

Some results settle a tie between two entities. A tie settled by `prefer_types` counts as exact, unless the name was misspelt. A tie settled in favour of a group, such as `European Union`, is judged by how the group itself matched.

## Skip the file for known corrections

If you already know the answers, pass them as a dictionary. Use `Reject` for a text that names no entity:

```python
from resolvekit.capabilities import Corrections, Reject

corrections = Corrections({
    "Congo": "country/COG",
    "Atlantis": Reject("not a real place"),
})
```

`corrections.to_csv("corrections.csv")` writes them to a file that `from_csv` reads and a person can edit.

## Read prose with another resolver

`parse()` follows the answers too. An answer for a column may be wrong in a sentence: `Congo` can mean one country in your table and the other in a report. Open a second resolver without the corrections to read text. `parse()` applies an answer only to a name that it finds, and it looks for the names in the loaded data, so an answer for any other text does nothing in a sentence.

## Verify it worked

Resolve the column again without `to` and check the summary. No row should remain ambiguous:

```python
resolver.bulk(country).summary().ambiguous   # 0
```

## Troubleshooting

**`CorrectionsError` when the resolver opens** means that the loaded data does not have an ID in `chosen`. The error names the file and the first ten rows. If the text is a code or the exact name of one entity, it also gives the ID, for example `country/COG` for the code `CG`. If the resolver loads only part of the data on purpose, use `Corrections.from_csv(path, strict=False)`. A text with an unknown ID then has no match, and `to_review` gives it the `match_reason` `capability_unknown_entity`.

**`ValueError` from `from_csv`** names the row or the line. A quotation mark may never be closed, or stand inside a value without being written twice. Two rows may give the same value and context different answers, a country may not be an ISO code, or a date may not be written as `2024-12-31`. Excel can change how dates are written when it saves a CSV. It also drops the zeros at the start of a code, so `004` becomes `4`. Import such a column as text.

**An answer is not used.** Spaces around the text do not count. Case, extra spaces inside it, a leading "the", quotation marks around it and a full stop at its end do not count either, unless the file also has a row with the exact text. Other differences do. If the file has different answers for "Congo" and "congo", neither applies to "CONGO", and `explain()` names the two rows. An answer for "Georgia" does not apply to "Georgia (1)", so give that text a row of its own. Check that the call has every part of the context that the row has.

## See also

- [Clean a DataFrame column](clean-a-dataframe-column.md) covers the automatic path, when no review is needed.
- [Handle ambiguous matches](handle-ambiguous-matches.md) shows how to inspect candidates and tiebreak policies before deciding what to put in `chosen`.
- [`Corrections` reference](../reference/api.md#corrections) lists the methods and the columns of the file.
