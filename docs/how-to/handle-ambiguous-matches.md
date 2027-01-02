# How to handle ambiguous matches

Some inputs genuinely match more than one entity. "Congo" maps to both the Democratic Republic of the Congo (`country/COD`) and the Republic of the Congo (`country/COG`), with close scores (0.941 and 0.934). resolvekit doesn't silently pick one — it tells you there's a collision and lets you decide what to do.

## The three behaviors

`resolve_id` controls ambiguity through `on_ambiguous`. The default is `"raise"`.

### Raise (default) — catch and inspect

```python
import resolvekit as rk
from resolvekit import AmbiguousResolutionError

try:
    rk.resolve_id("Congo")
except AmbiguousResolutionError as err:
    print(f"{len(err.candidates)} candidates:")
    for c in err.candidates[:2]:
        print(f"  {c.entity_id:<20}  {c.canonical_name}")
```

Output:

```
2 candidates:
  country/COD           Democratic Republic of the Congo
  country/COG           Republic of the Congo
```

`err.candidates` is a list of `CandidateSummary` objects, each with `.entity_id`, `.canonical_name`, and `.score`. Use it to route the input to a human-review queue or to build a correction map.

### Null — return `None` and handle downstream

```python
entity_id = rk.resolve_id("Congo", on_ambiguous="null")
# entity_id is None
```

Use `"null"` in pipelines where unresolved rows are handled by a later step — for example, logged for manual review or skipped entirely.

### Best — take the top candidate

```python
entity_id = rk.resolve_id("Congo", on_ambiguous="best")
# "country/COD"
```

`"best"` returns whichever candidate has the highest score. For "Congo" that is `COD`, whose score is higher by less than 0.01. A gap that small does not show which country was meant. Use `"best"` only when a wrong answer is better than no answer (reporting, fuzzy deduplication), not when accuracy matters.

`"best"` leaves out candidates that it has a reason not to choose. If none is left, `resolve_id` returns `None`, and `bulk()` gives no value. With `to=`, its warning counts the row:

- With a country in the context, as `country` or as a parent, the agencies and parties of other countries. "Ministry of Health" with `context={"country": "KE"}` gives no agency of another country.
  It gives another candidate only if that one matches as well as the one left out, such as also by its exact name.
- Entities about which your own [capabilities](write-your-own-capability.md#when-answers-disagree) disagree.

## Reading the AMBIGUOUS repr

*Added in v0.1.3.*

When a result is `AMBIGUOUS`, its repr lists the top candidates with their containing region and their IDs:

```python
r = rk.resolve("Congo")
print(repr(r))
# AMBIGUOUS — candidates:
#   Democratic Republic of the Congo, CD: country/COD (score=0.95)
#   Republic of the Congo, CG: country/COG (score=0.95)
# Pass the ID of the one you mean to entity(). If it is not listed, add context.
```

Pass the ID of the one you mean to [`entity()`](../reference/api.md#entity):

```python
rk.entity("country/COG").to("iso3")
# 'COG'
```

To settle the same name in a whole column, record the choice in [`Corrections`](reconcile-a-column-with-review.md). When the rows have a column that tells the candidates apart, such as a country, pass it as [context](refine-resolution-with-context.md) instead. `r.candidates` holds at most ten, so the one you mean can be missing when many entities share a name. `r.candidates_complete` is then `False`, and the repr says how many with exactly this name are left out. Context can find it: `country` finds places, and the national agency of that country.

## Inspecting ambiguity without resolving

`rk.resolve()` returns a `ResolutionResult` whether or not the input is ambiguous. Check `.is_ambiguous` before acting on the result:

```python
import resolvekit as rk

r = rk.resolve("Congo")

r.is_ambiguous   # True
r.status         # 'ambiguous'

# Inspect candidates
for c in r.candidates[:2]:
    print(f"{c.entity_id}  ({c.canonical_name})  score={c.score:.2f}")
```

Output:

```
country/COD  (Democratic Republic of the Congo)  score=0.95
country/COG  (Republic of the Congo)  score=0.95
```

`r.best_candidate` returns the first candidate without committing to a resolution:

```python
r.best_candidate
# CandidateSummary('country/COD', score=0.95 [geo] (1 evidence))
```

## Exploring candidates before deciding

When you're not sure which entities could match a term, use `diagnostics.search` to run a dry lookup against the loaded packs:

```python
resolver = rk.default()
hits = resolver.diagnostics.search("Congo", top_k=5)
```

Output:

```
[
    CandidateSummary('country/COD', score=0.95 [geo] (1 evidence)),
    CandidateSummary('country/COG', score=0.95 [geo] (1 evidence)),
]
```

This is useful interactively when building a correction map — you can see all plausible matches and decide which entity IDs to assign by hand.

## Narrowing with context

*Added in v0.1.3: `context=` now accepts a plain `dict` on every surface — no import needed.*

Context lets you constrain the candidate set before resolution. `entity_types` filters to a specific entity type, which prunes candidates that don't match — useful when a query like "Congo" could match both countries and sub-national regions depending on loaded packs:

```python
import resolvekit as rk

# Dict form — no import needed
r = rk.resolve("Congo", context={"entity_types": {"geo.country"}})

# ResolutionContext form — same result
from resolvekit import ResolutionContext
r = rk.resolve("Congo", context=ResolutionContext(entity_types=frozenset({"geo.country"})))

r.status   # 'ambiguous'
for c in r.candidates:
    print(f"{c.entity_id}  {c.canonical_name}")
```

Output:

```
country/COD  Democratic Republic of the Congo
country/COG  Republic of the Congo
```

The input is still ambiguous — context can't pick between two genuine countries with the same name — but the noise from sub-national regions is gone. A follow-up call with `on_ambiguous="best"` or a correction map can finish the job.

!!! info "Why"
    Context doesn't guess. It removes candidates that fail a hard constraint (wrong type, wrong parent). If two candidates both pass, resolution stays ambiguous.

## Preferring an entity type

Two organizations of different types can share an acronym. "CDC" is a data source in the United States, the Centers for Disease Control and Prevention, and an agency of the United Kingdom. List the type you want in `prefer_types`:

```python
rk.resolve("CDC").status
# 'ambiguous'

rk.resolve_id("CDC", prefer_types=["org.data_source"])
# 'dc/s/UsCentersForDiseaseControlAndPreventionCdc'

rk.bulk(["CDC", "UNICEF"], to="name", prefer_types=["org.data_source"])
# ['U.S. Centers for Disease Control and Prevention (CDC)', 'UNICEF']
```

The preference applies only when exactly one entity of that type carries the text as a code or name. If two do, or the match came from a corrected spelling or a partial match, the result stays ambiguous. There is one exception. When the correction alone gives one entity, but the corrected name is ambiguous, the preference applies to the corrected name. "Agency for Inetrnational Development" with `prefer_types="org.government_organization"` gives the United States agency. A preference never settles a result with the reason `ambiguous_without_country`, because an entity type does not give the country. [Limit aid agencies to one donor](refine-resolution-with-context.md#limit-aid-agencies-to-one-donor) describes it.

## Snapping to a known candidate list

When you already know the valid options from a dataset or a previous lookup, use `rk.snap` to pick the closest match from that list:

```python
import resolvekit as rk

r = rk.resolve("Congo")
candidate_ids = [c.entity_id for c in r.candidates[:2]]
# ['country/COD', 'country/COG']

rk.snap(query="DR Congo", candidates=candidate_ids)
# 'country/COD'

rk.snap(query="Republic of Congo", candidates=candidate_ids)
# 'country/COG'
```

`snap` resolves each candidate from your list and returns the one that `resolve` finds for the query. A list of names gives a name from the list: `rk.snap(query="Tanzanya", candidates=["Tanzania", "Kenya"])` is `'Tanzania'`. For another output of the match, pass `to=`. It returns `None` when `resolve` finds nothing, or an entity outside your list: `rk.snap(query="Germny", candidates=["France", "Kenya"])` is `None`. A candidate that has the query as one of its own names is still the answer. Pass a `max_distance` above the default of `0.5` for the closest candidate when `resolve` finds nothing: `rk.snap(query="Gbon", candidates=["country/GAB"], max_distance=0.6)` is `'country/GAB'`.

The list decides between entities that `resolve` cannot tell apart. `rk.resolve("Virgin Islands")` is ambiguous, and `rk.snap(query="Virgin Islands", candidates=["country/VIR", "country/FRA"])` is `'country/VIR'`. A part of a name is accepted if a search finds it in no other loaded name: `rk.snap(query="Papua", candidates=["country/PNG"])` is `'country/PNG'`.

When the query is a name of several candidates, `snap` chooses among them as `resolve` would, and returns `None` if that is ambiguous. `rk.snap(query="Congo", candidates=candidate_ids)` is `None`. A query that equals a candidate as text is that candidate: `rk.snap(query="Congo", candidates=["Congo", "DR Congo"])` is `'Congo'`.

## Handling ambiguity in bulk

`rk.bulk` defaults to `on_ambiguous="warn"`. Ambiguous rows have no value, and one warning counts them and names a few:

```python
import pandas as pd
import resolvekit as rk

countries = pd.Series(["United States", "Congo", "Germany"])
iso3s = rk.bulk(countries, to="iso3")
# ResolvekitWarning: to='iso3' gives no value for these:
#   1 row ambiguous: 'Congo' (country/COD or country/COG).
# 0    USA
# 1    NaN
# 2    DEU
# dtype: str

# Find the rows that need attention
detail = rk.bulk(countries).unnest()
print(countries[detail["status"] == "ambiguous"].to_list())
# ['Congo']
```

Pass `on_ambiguous="null"` to accept these rows without the warning. Switch to `on_ambiguous="raise"` if you want the job to fail fast on any ambiguous input, or `"best"` to accept the top candidate throughout.

!!! warning "Heads up"
    `"best"` in bulk takes the top-ranked candidate for every ambiguous row that [has one](#best-take-the-top-candidate), with no per-row review. It still raises `AmbiguousResolutionError` for a row whose exact-match evidence is incomplete, because no candidate can be ranked first. Use `rk.resolve(value).candidates` to inspect a sample of ambiguous inputs before enabling `"best"` on data where entity accuracy matters.

## Next

- [Refine resolution with context](refine-resolution-with-context.md) — the full context key vocabulary, country names in context, and per-row context for bulk operations.
- [Resolver reference](../reference/resolver.md) — `ResolutionContext` fields and `on_ambiguous` across all resolver methods.
- [How resolution works](../explanation/how-resolution-works.md) — why two candidates can score identically and how the pipeline decides what to surface as ambiguous versus resolved.
