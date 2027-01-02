# Scores

The `score` of a `ResolutionResult` runs from 0 to 1 and says how well the text agrees with the name that it matched. It has not been validated as a probability, so 0.8 does not mean that 80% of such matches are correct.

| Match | Score |
| --- | --- |
| A code | 0.97 |
| A name as it is stored | 0.95 |
| A name with spelling mistakes, or with words missing or added | 0.75 to 0.92 |

Countries, places, organizations, and your own records share this scale. Within the last row, the score falls with each difference and rises with the number of letters that agree. The weights are fitted on labelled texts, and can change with a new version of the package.

The score does not decide whether a name matches. The matcher first rules out names with too many differences, and then scores what is left. See [how resolution works](how-resolution-works.md#weighing-the-differences).

Entities returned by `parse()` and `parse_bulk()` carry a `score` too. Each extracted span is scored in the same way as a query to `resolve()`.

## What the score reflects

```python
import resolvekit as rk

result_exact = rk.resolve("Germany")
print(result_exact.score)  # 0.95
print(result_exact.match_tier)  # exact_name

result_fuzzy = rk.resolve("Germny")   # one letter missing
print(result_fuzzy.score)  # 0.8137
print(result_fuzzy.match_tier)  # fuzzy
print(result_fuzzy.is_spelling_correction)  # True
```

Both resolve to `country/DEU`. A code such as `"DEU"` or `"DE"` has the tier `exact_code` and the score 0.97. `"Mozambqeu"`, with two wrong letters, scores 0.79.

!!! note
    `match_tier` tells you *how* the match was made (`exact_code`, `exact_name`, `fuzzy`, `fts`, or `suggested` for a suggestion from [your own capability](../how-to/write-your-own-capability.md)). `score` grades the evidence for that match.

## Ambiguous results

When two or more entities fit the text equally well, the result status is `ambiguous` and `result.score` is `None`. Each *candidate* carries its own score via `result.candidates`.

```python
import resolvekit as rk

result = rk.resolve("Congo")
print(result.is_ambiguous)        # True
print(result.score)               # None

for c in result.candidates[:2]:
    print(c.entity_id, round(c.score, 3))
# country/COD 0.95
# country/COG 0.95
```

The Democratic Republic of the Congo and the Republic of the Congo are both called "Congo".

### Controlling ambiguous behavior

`resolve_id` raises `AmbiguousResolutionError` by default. Use `on_ambiguous` to change that:

```python
from resolvekit import AmbiguousResolutionError

# raise (default)
try:
    rk.resolve_id("Congo")
except AmbiguousResolutionError as e:
    top_two = e.candidates[:2]   # list of CandidateSummary

# return None
rk.resolve_id("Congo", on_ambiguous="null")   # None

# pick the first candidate
rk.resolve_id("Congo", on_ambiguous="best")   # "country/COD"
```

`on_ambiguous="best"` silently picks the top candidate. Use it only when downstream logic can tolerate occasional misidentification.

## Near misses

A `no_match` result has no score of its own. The closest names are in `result.candidates`, each with a score, and `result.reasons` says what rules out the first:

```python
result = rk.resolve("Heard & Islands")

print(result.status)   # no_match
print(result.score)    # None
print(result.reasons)  # (<ReasonCode.PARTIAL_NAME: 'partial_name'>,)
print(result.candidates[0].entity_id, result.candidates[0].score)  # country/HMD 0.5949
```

[How resolution works](how-resolution-works.md#decision) lists the reasons. A candidate that the context leaves out, or whose country is missing, can have the score of an exact name. So a high score in `candidates` does not mean that the name was accepted.

## Accept only some kinds of match

`min_tier` sets the weakest kind of match to accept. With `min_tier="exact"`, a call accepts only codes and names as typed:

```python
rk.resolve("Frnace").entity_id                  # country/FRA
rk.resolve("Frnace", min_tier="exact").status   # no_match
```

For `parse()` and `parse_bulk()`, `min_score=` drops mentions that score lower:

```python
rk.parse("Leaders from Kenya met in Nairobi", min_score=0.9)
```

## Inspecting a decision

`result.explain(verbosity="full").as_text()` re-runs the pipeline with full tracing and prints the scorecard:

```python
import resolvekit as rk

result = rk.resolve("Germany")
print(result.explain(verbosity="full").as_text())
```

Output:

```
Resolution Scorecard
============================================================
Query: "Germany"
Normalized: "germany"
Status: RESOLVED
Entity: country/DEU
Score: 95.0%
Reasons: exact_name_match
Primary Source: exact_name
Pack: geo
Match Tier: exact_name

Match Details:
----------------------------------------
  Sources:
    - exact_name on name (score: 0.950)
      matched "Germany"
  Why this match:
    - matched name "Germany" exactly
    ...
```

Three verbosity levels exist:

| Level | What's included |
|-------|-----------------|
| `"minimal"` | The decision: query, status, entity ID, score, reasons, capability answers, applied rules, primary source, pack, match tier |
| `"standard"` (default) | + sources, why the name matched, alternatives |
| `"full"` | + trace events and the time taken |

`as_text()` is for terminals and logs. `as_markdown()` and `as_json()` return the same data in other formats.

!!! note
    `explain()` re-executes the pipeline with a trace sink attached, so it's slower than a normal `resolve()` call. Call it when debugging a specific result, not in batch paths.

## Accuracy and multilingual coverage

The weights are fitted mainly on English texts about countries and organizations. Country names in French, Spanish, and German resolve reliably. Other languages have fewer names in the data, so more texts give no match.

A misspelt name with a high score can still be wrong, mostly when the text is a name that the data lacks. Check corrected names in a column with [`review`](../how-to/reconcile-a-column-with-review.md).

## Next

- [How resolution works](how-resolution-works.md) describes how names are found and compared.
- [Configure matching](../how-to/configure-matching.md) covers the capabilities, which select how names are matched.
- [API reference](../reference/api.md) covers `ResolutionResult`, `explain()`, and `on_ambiguous` parameter details.
