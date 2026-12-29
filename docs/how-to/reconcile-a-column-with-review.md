# How to reconcile a column with a human-in-the-loop review

Store the values that match a code or name exactly, send the rest to a person as a CSV, then add their decisions and run the column again. The result is a [`Crosswalk`](../reference/api.md#crosswalk): a `value → entity_id` table you can save and apply to later data.

## Before you start

- Bundled geo data ships in the wheel, so country-level resolution needs no download.
- pandas is optional. The round-trip works on a plain `list`. With a `pd.Series` or `pl.Series`, the output keeps that shape.
- This guide assumes you've seen [`bulk`](clean-a-dataframe-column.md). Reconciliation is `bulk` plus a review step for the rows `bulk` can't decide alone.

## The result

The column holds an exact name (`France`), a name shared by two countries (`Congo`), a typo (`Frnace`), and a place that is not in the data (`Atlantis`). After one review pass:

| # | country  | iso3 |
|---|----------|------|
| 0 | France   | FRA  |
| 1 | Congo    | COG  |
| 2 | Congo    | COG  |
| 3 | Frnace   | FRA  |
| 4 | Atlantis | None |
| 5 | France   | FRA  |

A reviewer chose the Republic of the Congo for `Congo`, accepted France for `Frnace`, and marked `Atlantis` as ignored.

## Steps

### 1. Resolve the column

Call `bulk` with `to=None` to get a [`BulkResult`](../reference/api.md#bulkresult) instead of a finished column:

```python
import resolvekit as rk

country = ["France", "Congo", "Congo", "Frnace", "Atlantis", "France"]

result = rk.bulk(values=country, to=None)
result.summary()
# ResolutionSummary(total=6, resolved=4, ambiguous=2, no_match=0, error=0)
```

Four rows resolved, but only the two `France` rows matched a name as typed. `Frnace` and `Atlantis` are spelling corrections, and the one for `Atlantis` is wrong: it resolved to the Faroe Islands.

### 2. Export the values that need a decision

`to_review` writes one row for each distinct value that is ambiguous, has no match, or resolved without an exact match:

```python
result.to_review("review.csv")
```

```csv
value,status,match_tier,cand_1_id,cand_1_name,cand_1_score,cand_2_id,cand_2_name,cand_2_score,cand_3_id,cand_3_name,cand_3_score,chosen,note
Congo,ambiguous,,country/COD,Congo [DRC],0.9409,country/COG,Congo [Republic],0.9343,,,,,
Frnace,resolved,fuzzy,country/FRA,France,0.9415,,,,,,,,
Atlantis,resolved,fuzzy,country/FRO,Faroe Islands,0.7428,country/BMU,Bermuda,0.6727,groups/NATO,North Atlantic Treaty Organization,0.3761,,
```

`match_tier` says how a resolved value was matched, and its first candidate is the current match. See [score and match tiers](../explanation/scores.md). `France` is not in the file, because it matched a name exactly. If no value needs a decision, the file holds only the header.

The file opens in Excel with its accents. Save it there as "CSV UTF-8". To read it with Python's `csv` module, use `encoding="utf-8-sig"`.

You can write to the same file again, for example with next month's data. Rows with a choice, a note, or text in a column that you added stay, and new values are added below them. Rows that nobody filled in are replaced. If the path holds a CSV without the columns `value` and `chosen`, `to_review` raises `ValueError` and leaves the file as it is.

To send fewer values to review, pass `min_tier` to both `to_review` and `to_crosswalk`:

| `min_tier` | Stored without review |
|---|---|
| `"exact"` (default) | codes and names |
| `"acronym"` | codes, names, and acronyms |
| `"fts"` | codes, names, acronyms, and full-text matches |
| `None` | every resolved value, including spelling corrections, except suggestions |

Suggestions come from [your own capability](write-your-own-capability.md) and always go to review, with the `match_tier` `suggested`. The names mean the same as in [`resolve`](../reference/api.md#resolve). Values decided by an earlier crosswalk, `IGNORE` included, are stored at every setting.

Some results settle a tie between two entities. A tie settled by `prefer_types` counts as exact. A tie settled in favour of a group, such as `European Union`, is judged by how the group itself matched.

Export and import from the original `BulkResult` so the review can check every occurrence of each value, including any resolved rows. The CSV and crosswalk store one choice per exact input value. A value resolved with a date or another context per row is stored when every row gave the same entity. Rows that gave different entities, or a mix of matches, ambiguous results and no match, need separate choices, which one crosswalk cannot record.

When combining results, keep the same candidate IDs and pack for each repeated value. A filled CSV with different choices for the same value also raises `ValueError`.

### 3. Fill in the `chosen` column

Edit `review.csv` in a spreadsheet or text editor. Put an entity ID in the `chosen` column for each value, or the word `IGNORE` to map the value to nothing. To accept the current match, copy `cand_1_id`:

```csv
value,status,...,chosen,note
Congo,ambiguous,...,country/COG,picked Republic of the Congo
Frnace,resolved,...,country/FRA,typo
Atlantis,resolved,...,IGNORE,not a real place
```

The `chosen` value is an entity ID (`country/COG`), not a code like `COG`. The same decisions then work for any output, such as `iso3` or `dcid`. The `note` column is for the reviewer and is ignored on read. It holds `capability_rejected` if a [capability of your own](write-your-own-capability.md) rejected the value, followed by the reason if it gave one, and is empty otherwise.

### 4. Build the crosswalk and re-run

`to_crosswalk` stores the exact matches from step 1 and the decisions from the filled file. Pass the result to `bulk` as `crosswalk=`:

```python
crosswalk = result.to_crosswalk(review="review.csv")
len(crosswalk)        # 4: France from step 1, and three decisions

iso3 = rk.bulk(values=country, to="iso3", crosswalk=crosswalk)
# ['FRA', 'COG', 'COG', 'FRA', None, 'FRA']
```

A value in the crosswalk skips resolution, so `Congo` returns `COG` and `Atlantis` returns `None`. A value that is not in the crosswalk is resolved as usual.

If some values still have no decision, `to_crosswalk` leaves them out and warns with their number. Without the review file, this example warns about three values.

### 5. Save the crosswalk to reuse it

Save the crosswalk and load it for the next extract. Values it already holds need no second review:

```python
crosswalk.to_csv("country_crosswalk.csv")

# ... next run, possibly a fresh process ...
crosswalk = rk.Crosswalk.from_csv("country_crosswalk.csv")
rk.bulk(values=new_country_column, to="iso3", crosswalk=crosswalk)
```

The saved file has one row per value. Its `action` is `map`, or `ignore` for ignored values:

```csv
value,action,entity_id
France,map,country/FRA
Congo,map,country/COG
Frnace,map,country/FRA
Atlantis,ignore,
```

## Skip the file for known corrections

If you already know the corrections, build the crosswalk directly with `from_dict`, without a review file. Use `rk.IGNORE` to drop a value:

```python
crosswalk = rk.Crosswalk.from_dict({
    "Congo": "country/COG",
    "Atlantis": rk.IGNORE,
})
rk.bulk(values=country, to="iso3", crosswalk=crosswalk)
# ['FRA', 'COG', 'COG', 'FRA', None, 'FRA']
```

This is the same object `to_crosswalk` returns, so a hand-written correction map and a reviewed one are interchangeable.

## Reconcile a dict, keep the keys

`bulk` accepts a `dict` and returns one with the same keys. The values are reconciled (and deduplicated) and projected back:

```python
rk.bulk(values={"hq": "France", "branch": "France", "other": "Germany"}, to="iso3")
# {'hq': 'FRA', 'branch': 'FRA', 'other': 'DEU'}
```

`crosswalk=` works here too, and in the pandas and polars accessors.

## Verify it worked

Re-run the finished column through `bulk` with `to=None` and check the summary. No row should remain ambiguous:

```python
check = rk.bulk(values=country, to=None, crosswalk=crosswalk)
check.summary().ambiguous   # 0
```

## Troubleshooting

**`to_review()` warns that it left out values**, and `to_crosswalk()` raises `ValueError` for a filled CSV that supplies a choice for such a value, when the rows of the value have different outcomes. For example, `Congo` under two countries gives two entities, which need independent choices. Split the input into groups that share the same context and run the review separately for each group with that fixed context. Apply each resulting crosswalk only to its corresponding group. For an older filled CSV, use the original inputs to regenerate the affected reviews. A saved crosswalk carries a single choice per text value and has no row context to recover.

**`CrosswalkError: crosswalk references N unknown entity-id(s)`** occurs when a `chosen` (or `from_dict`) entity ID doesn't exist in the loaded data. Either a data rebuild changed the ID, or the file holds a code such as `COG` in place of the ID `country/COG`. [`rk.resolve_id`](../reference/api.md#resolve-id) gives the ID of a name. Fix the IDs, or build the crosswalk with `strict=False` to downgrade unknown IDs to per-value misses (they follow `on_no_match`) instead of raising:

```python
crosswalk = rk.Crosswalk.from_csv("country_crosswalk.csv", strict=False)
```

## See also

- [Clean a DataFrame column](clean-a-dataframe-column.md) covers the automatic path, when no review is needed.
- [Handle ambiguous matches](handle-ambiguous-matches.md) shows how to inspect candidates and tiebreak policies before deciding what to put in `chosen`.
- [`Crosswalk` reference](../reference/api.md#crosswalk) lists the full constructor, methods, and CSV formats.
