# Confidence scores

*As of v0.1.*

The `confidence` field on a `ResolutionResult` is a score on a scale from 0 to 1. It has not been validated as a probability, so a value of `0.93` does not mean that 93% of such matches are correct. The score is computed from features of the input text and the candidate. For geographic data its scale is fitted on labelled resolution data. For organizations and your own records it follows fixed rules. A higher score means stronger evidence for the match.

Each data pack has a built-in decision threshold (around 0.70 with calibration). A result below the threshold is `no_match`. A result above it is `resolved`, or `ambiguous` when another candidate scores nearly as high.

The same confidence field appears on entities returned by `parse()` and `parse_bulk()`. Each extracted span is scored in the same way as a query to `resolve()`. When you use the `as_of` temporal filter, candidates outside their validity window are dropped before scoring runs, so the confidence you see is already conditioned on the entity existing at the queried point in time (see [knowledge graph and temporal data](knowledge-graph.md) for how validity windows work).

## What the score reflects

Match quality drives the score directly. An exact code or canonical-name match scores near 1.0. A fuzzy or typo-corrected match scores lower because the pipeline is less certain the input maps to that entity.

```python
import resolvekit as rk

result_exact = rk.resolve("Germany")
print(result_exact.confidence)  # ≈ 0.952
print(result_exact.match_tier)  # exact_name

result_fuzzy = rk.resolve("Germny")   # one character missing
print(result_fuzzy.confidence)  # ≈ 0.947
print(result_fuzzy.match_tier)  # fuzzy
print(result_fuzzy.is_spelling_correction)  # True
```

Both resolve to `country/DEU`. A canonical-name query like `"Germany"` hits `exact_name`; a code query like `"DEU"` or `"DE"` hits `exact_code` and scores slightly higher (≈ 0.973). `"Germny"` matches only after its spelling is corrected, so its tier is `fuzzy` and `is_spelling_correction` is `True`. A corrected name scores below the same name typed correctly, and the score usually falls with each wrong letter: `"Mozambqeu"`, with two, scores ≈ 0.825.

!!! note
    Exact confidence values shift slightly when the calibrator is retrained on new labelled data. Treat reported floats as approximate.

!!! note
    `match_tier` tells you *how* the match was made (`exact_code`, `exact_name`, `fuzzy`, `fts`, `acronym`, or `suggested` for a suggestion from [your own function](../how-to/match-with-your-own-function.md)). Confidence scores the evidence for that match.

## Ambiguous results

When two or more entities score close enough that the pipeline can't pick one, the result status is `ambiguous` and `result.confidence` is `None`. Each *candidate* carries its own confidence score via `result.candidates`.

```python
import resolvekit as rk

result = rk.resolve("Congo")
print(result.is_ambiguous)        # True
print(result.confidence)          # None

for c in result.candidates[:2]:
    print(c.entity_id, round(c.confidence, 3))
# country/COD ≈ 0.941
# country/COG ≈ 0.934
```

The gap between the two scores is too small to confidently pick one. Democratic Republic of the Congo and Republic of the Congo are both plausible matches.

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

# pick the highest-scoring candidate
rk.resolve_id("Congo", on_ambiguous="best")   # "country/COD"
```

`on_ambiguous="best"` silently picks the top candidate. Use it only when downstream logic can tolerate occasional misidentification.

## Near-miss no_match results

A `no_match` result caused by a *below-threshold* score still carries `result.confidence`. That distinguishes a near-miss from a true no-candidate.

```python
import resolvekit as rk
from resolvekit.capabilities import ConfidenceThreshold

r = rk.Resolver.auto(capabilities=[ConfidenceThreshold(0.99)])
result = r.resolve("Germny")

print(result.status)       # no_match
print(result.confidence)   # ≈ 0.947
print(result.reasons)      # [<ReasonCode.BELOW_CONFIDENCE_THRESHOLD: 'below_confidence_threshold'>]
r.close()
```

Here `confidence ≈ 0.947` tells you there's a strong candidate (`country/DEU`) that just didn't clear the stricter threshold. A confidence of `None` on a `no_match` means no candidate was scored. `result.candidates` can still hold spelling suggestions.

A spelling correction of text that is too short is also a near miss. It keeps its confidence and its candidate, with the reason `weak_spelling_correction`:

```python
result = rk.resolve("Germnyy")        # two wrong letters in seven

print(result.status)                  # no_match
print(result.confidence)              # ≈ 0.873
print(result.candidates[0].entity_id) # country/DEU
```

Text that is only part of the name of an organization or group is usually a near miss too, with the reason `partial_name`. Its confidence can be above the threshold:

```python
result = rk.resolve("Aviation")

print(result.status)                  # no_match
print(result.confidence)              # ≈ 0.85
print(result.candidates[0].entity_id) # org/oecd:agency:HRV:29
```

[How resolution works](how-resolution-works.md#decision) gives the lengths and the rule for partial names.

## Confidence and the kind of match

A corrected typo of one name can score as high as another name typed correctly, so a threshold cannot separate the two. `min_tier` sets the weakest kind of match to accept instead. With `min_tier="exact"`, a call accepts only codes and names as typed:

```python
rk.resolve("Frnace").entity_id                  # country/FRA
rk.resolve("Frnace", min_tier="exact").status   # no_match
```

## Adjusting the threshold

The default threshold (~0.70) is tuned for country and geo entity resolution. Set another one with the `ConfidenceThreshold` capability when you build the resolver:

```python
import resolvekit as rk
from resolvekit.capabilities import ConfidenceThreshold

# Stricter: only accept near-certain matches
strict = rk.Resolver.auto(capabilities=[ConfidenceThreshold(0.95)])

# More permissive: accept uncertain fuzzy matches
lenient = rk.Resolver.auto(capabilities=[ConfidenceThreshold(0.55)])
```

A lower threshold increases recall but also increases false positives. A higher threshold reduces false positives but returns `no_match` on inputs the default would resolve. The right value depends on how you handle unresolved rows downstream.

!!! warning "Heads up"
    `ConfidenceThreshold` applies to all loaded packs unless you [scope it to one domain](../how-to/configure-matching.md). `resolve()` and `bulk()` have no per-call override. If you need different thresholds for different inputs, build two resolvers.

## Inspecting a decision

`result.explain(verbosity="full").as_text()` re-runs the pipeline with full tracing and prints the scorecard:

```python
import resolvekit as rk

result = rk.resolve("Germany")
print(result.explain(verbosity="full").as_text())
```

Output (observed):

```
Resolution Scorecard
============================================================
Query: "Germany"
Normalized: "germany"
Status: RESOLVED
Entity: country/DEU
Confidence: 95.2%
Reasons: exact_name_match
Primary Source: geo_exact_name
Pack: geo
Match Tier: exact_name

Match Details:
----------------------------------------
  Sources:
    - geo_exact_name on name.canonical (score: 1.000)
      matched "germany"
    - geo_fuzzy on fuzzy (score: 1.000)
      matched "germany"
  Key Features:
    exact_name_hit: Yes
    ...
```

Three verbosity levels exist:

| Level | What's included |
|-------|-----------------|
| `"minimal"` | The decision: query, status, entity ID, confidence, reasons, matcher answers, applied rules, primary source, pack, match tier, refinement hints |
| `"standard"` (default) | + source contributions, constraints, key features, why the name matched, alternatives |
| `"full"` | + raw trace events, per-stage timing |

`as_text()` is for terminals and logs. `as_markdown()` and `as_json()` return the same data in other formats.

!!! note
    `explain()` re-executes the pipeline with a trace sink attached, so it's slower than a normal `resolve()` call. Call it when debugging a specific result, not in batch paths.

## Accuracy and multilingual coverage

The scale fits countries and geo places queried in English best, because the labelled data is primarily English.

Multilingual coverage is uneven. French, Spanish, and German country names resolve reliably; other languages have thinner name dictionaries. For non-English inputs, use the score to order results. A 0.80 on a French query carries more uncertainty than a 0.80 on an English one.

Scores for organizations (companies, lenders, political parties) are not fitted on labelled data. Use them to order results too.

## Next

- [How resolution works](how-resolution-works.md) describes the pipeline stages that produce candidates and features before scoring.
- [Configure matching](../how-to/configure-matching.md) covers `ConfidenceThreshold` and the other capabilities.
- [API reference](../reference/api.md) covers `ResolutionResult`, `explain()`, and `on_ambiguous` parameter details.
