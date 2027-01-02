# How to refine resolution with context hints

*Added in v0.1.3.*

Context hints narrow the candidate set before the resolution pipeline scores anything. They work by filtering or prioritizing candidates that match the constraint — entity type, country, parent ID, or other attributes — which resolves many inputs that would otherwise come back `AMBIGUOUS` or as the wrong entity.

## Pass context as a plain dict

Every resolution surface accepts `context=` as a plain `dict`. No import needed.

```python
import resolvekit as rk

# With bundled data, France resolves unambiguously:
rk.resolve("France")
# ResolutionResult(status='resolved', entity_id='country/FRA', ...)

# With more data packs loaded, entity_types pins the domain explicitly:
rk.resolve("France", context={"entity_types": {"geo.country"}})
# ResolutionResult(status='resolved', entity_id='country/FRA', ...)
```

The valid context keys are:

| Key | Type | What it does |
|-----|------|-------------|
| `country` | `str` | ISO alpha-2 (`"FR"`) or alpha-3 (`"FRA"`) or country name (`"France"`). `"UK"`, `"EL"` and `"UAE"` stand for the United Kingdom, Greece and the United Arab Emirates, and withdrawn codes such as `"YU"` for the country that had them — restricts places to that country and what is inside it, and chooses between national agencies with the same name. The UN, the EU, NATO and other bodies with member countries are in no country, so with any `country` they do not match. With `parent_ids` as well, a place has to pass both |
| `entity_types` | `set[str]` or `list[str]` | Restrict to these entity types, e.g. `{"geo.country"}`, `["org.institution"]`. `["org"]` stands for every organization, with the UN, the EU and other bodies with member countries, and `["geo"]` for every type of `geo` |
| `parent_ids` | `list[str]` | Restrict to entities within one of these entity IDs, at any depth. The parent itself is left out. The ID or the name of a country group, such as `"groups/NATO"` or `"NATO"`, stands for its members on `as_of`, or today. The name of a region, such as `"Africa"`, [means what it does in `within()`](list-entities-in-a-region.md#know-what-the-name-of-a-region-means). A country needs its ID, such as `"country/KEN"`. Entities of a custom data pack are not filtered |
| `attributes` | `dict` | Restrict to records whose stored attributes have these values, e.g. `{"sex": "Female"}`. A list accepts any of its values |
| `as_of` | `date` or ISO date `str` | Resolve against entities valid at this date |
| `hints` | `dict` | Values for [capabilities of your own](write-your-own-capability.md). They restrict nothing by themselves |

An unknown key raises `UnknownContextKeyError` immediately and lists the valid ones:

```python
try:
    rk.resolve("Germany", context={"region": "Europe"})
except rk.UnknownContextKeyError as e:
    print(e.valid)
    # ['as_of', 'attributes', 'country', 'entity_types', 'hints', 'parent_ids']
```

The same error is raised for a valid key that none of the searched data can apply. Your own records from `from_records()` have no country, parent or dates, so with those records alone only `entity_types` and `attributes` work. If your records have a column `country`, load it with `attrs=` and pass `context={"attributes": {"country": "UG"}}` in place of `context={"country": "UG"}`. With `domain="org"`, `country` is accepted, but it does not read your column. Beside the bundled countries, `country` limits the countries and leaves your records as they are. Filter your records by [their attributes](#filter-by-attributes).

A value that nothing loaded can match raises a `ResolvekitWarning`. Calls that look nothing up, such as those with empty text or a spent `timeout`, do not warn.

- `entity_types` takes a full type or the name of a domain. Some types also match others. `geo.city`, for example, also matches `geo.admin1` to `geo.admin5`, so it does not warn while one of those is loaded. The warning names the module that holds the type, such as `geo.cities` for `geo.city`, or the nearest loaded type. With your own records, the types are those of the loaded records. `entity_type=` in `suggest()` and `within()` also warns about a type that is not loaded. There, `geo.city` matches only cities. `within()` also lists the administrative areas that `geo.cities` has too, such as Munich. `suggest()` and `within()` accept the name of a domain too.
- A name that publishers use for different countries, such as `"MENA"`, raises `AmbiguousGroupError` if no region with that name has any of them.
- A `parent_ids` entry warns when no loaded module describes that entity or links to it, and it is no group. Organization modules also accept any ISO 3166-1 country, such as `country/KEN`, without geography data, because they limit national agencies to the donor countries you name.
- An attribute name warns when no loaded record has the attribute.
- A `country` code, such as `"ZZ"`, warns when no loaded country has it, and no place matches. A resolver without country data ignores the code for places.

## Context works on all resolution surfaces

`context=` is accepted on these calls:

```python
rk.resolve("...", context={...})
rk.resolve_id("...", context={...})
rk.bulk(..., context={...})
rk.snap(query="...", context={...})
rk.parse("...", context={...})
rk.parse_bulk(..., context={...})
```

In `suggest()`, the context holds only hints for your own [rerankers](rerank-candidates.md). Narrow it with `domain=` or `entity_type=`.

The pandas and polars accessors also accept it:

```python
import pandas as pd
import resolvekit.pandas

df = pd.DataFrame({"country": ["France", "Kenya"]})
df["country"].resolvekit.resolve("iso3", context={"entity_types": {"geo.country"}})
```

`ResolutionContext` objects continue to work everywhere — the dict form is a shortcut for the common case:

```python
from resolvekit import ResolutionContext
# these are equivalent:
rk.resolve("France", context={"entity_types": {"geo.country"}})
rk.resolve("France", context=ResolutionContext(entity_types=frozenset({"geo.country"})))
```

## Restrict by entity type

Use `entity_types` when the same name exists in multiple domains or as multiple entity types, and you know which you want:

```python
# Works on any name that could match both geo and org entities
rk.resolve("Sudan", context={"entity_types": {"geo.country"}})
# ResolutionResult(status='resolved', entity_id='country/SDN', ...)

# Without the filter, "Antarctica" is the continent, which has no ISO code
rk.bulk(
    ["Antarctica", "France", "Japan"],
    context={"entity_types": {"geo.country"}},
    to="iso3",
)
# ['ATA', 'FRA', 'JPN']
```

!!! info "Why"
    Context doesn't force a match. It removes candidates that fail a hard constraint. If two candidates both pass, resolution stays `AMBIGUOUS`.

## Limit aid agencies to one donor

National agencies often have names that bodies in other countries have too. "Ministry of Industry and Trade" is the name of one agency in the OECD list, that of Czechia, but Kenya and Vietnam have such a ministry as well. A name like this is ambiguous until the context names the country of the agency:

```python
name = "Ministry of Industry and Trade"

result = rk.resolve(name)
result.status, result.reasons
# ('ambiguous', (ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY,))

result.candidates[0].entity_id
# 'org/oecd:agency:CZE:9'

rk.resolve_id(name, context={"country": "CZ"})
# 'org/oecd:agency:CZE:9'
```

With another country, the result stays ambiguous, because the country in a dataset is often the recipient and not the donor. To leave out the national agencies of every other donor, put the country's entity ID in `parent_ids`:

```python
rk.resolve(name, context={"country": "KE"}).status
# 'ambiguous'

rk.resolve(name, context={"parent_ids": ["country/KEN"]}).status
# 'no_match'

rk.resolve_id(name, context={"parent_ids": ["country/CZE"]})
# 'org/oecd:agency:CZE:9'
```

An acronym in brackets changes this only if it would match alone. "Ministry of Economy and Finance (MEF)" with the country Cambodia stays ambiguous, because "MEF" does not say that it is the ministry of Italy.

Multilateral agencies and other organizations are still matched. So is a national agency with a name of its own, such as "Department for International Development" or "USDA", with any `country`. "EPA" matches the agency of the United States without a country, and is ambiguous with another one. An acronym follows the full name: "MAG", for the Ministry of Agriculture and Livestock of Ecuador, is ambiguous until the context names Ecuador. Six acronyms that only one agency has, such as "HHS", match without it. Part of a name does not match an agency of another country. A name that you add to an agency with `augment()` needs no country.

Companies match with any `country` too, because a company works in many countries. To accept only those of the country, compare `country_code`, which is the country that a company is registered in:

```python
r = rk.resolve("Siemens AG", context={"country": "JP"})
r.entity_id, r.entity.country_code
# ('figi/BBG001S69GV4', 'DE')
```

Political parties follow the same rule as national agencies. The parties in the data are of the United States and Puerto Rico, so "Green Party" and "Conservative Party" are ambiguous until the context has the United States. "Socialist Party USA" and other names that only one party has match without it. `parent_ids` does not leave out parties:

```python
rk.resolve("Green Party").reasons
# (ReasonCode.AMBIGUOUS_WITHOUT_COUNTRY,)

rk.resolve_id("Green Party", context={"country": "US"})
# 'politicalParty/GreenParty'
```

The names that need their country are in [`national_names.json`](https://github.com/jm-rivera/resolvekit/blob/main/src/resolvekit/_core/matching/data/national_names.json). A language model sorted them, and no person has checked them.

## Use country names in context

The `country` key accepts ISO alpha-2 (`"FR"`), ISO alpha-3 (`"FRA"`), and plain country names (`"France"`). Names are resolved to country codes automatically:

```python
# All three of these set the same constraint:
rk.resolve("Paris", context={"country": "FR"})
rk.resolve("Paris", context={"country": "FRA"})
rk.resolve("Paris", context={"country": "France"})
```

The country itself matches too, so a column of country names can keep its column of codes as context. `parent_ids` accepts only what is inside the parent:

```python
rk.resolve_id("Russia", context={"country": "RU"})
# 'country/RUS'

rk.resolve_id("Russia", context={"parent_ids": ["country/RUS"]})
# 'org/oecd:agency:RUS:1' (the aid agency listed as "Russia")
```

The text must be a whole name or a code of the country, with at most one wrong letter. "Guinea" with `{"country": "GW"}` gives no match, although Guinea-Bissau contains the word.

When a country and a place inside it have the same name, such as Luxembourg, the country is returned. Add `entity_types` to get the place, for example `{"country": "LU", "entity_types": {"geo.admin1"}}`.

An ambiguous or unrecognized country name raises `ValueError` with a did-you-mean suggestion:

```python
try:
    rk.resolve("Paris", context={"country": "Congo"})
except ValueError as e:
    print(e)
    # cannot resolve country name 'Congo' — ambiguous (did you mean 'CD' or 'CG'?);
    # pass an ISO code
```

In a column of context for `bulk()`, such a name is [an error of its row](clean-a-dataframe-column.md#per-row-context), and a blank cell is no context. In `resolve()`, `{"country": ""}` and `{"country": None}` are no context either.

!!! note
    City-level disambiguation with `country=` requires the remote geo data packs. For "London" with `{"country": "GB"}`, call `rk.download("geo.cities")` once and use `Resolver.from_modules(module_ids=["geo.countries", "geo.cities"])`. Cities that are also administrative areas, such as Paris and Munich, are in `geo.cities` too. Country-level resolution and org resolution work with the bundled packs.

## Filter by attributes

`attributes` keeps the records whose stored attributes have the values you give. It works in every domain, and most of all with your own columns:

```python
from resolvekit import Resolver

rows = [
    {"id": "f", "name": "Enrolment", "sex": "Female"},
    {"id": "m", "name": "Enrolment", "sex": "Male"},
]
resolver = Resolver.from_records(rows, name="name", id="id", attrs="rest")

resolver.resolve_id("Enrolment", context={"attributes": {"sex": "Female"}})
# 'custom/f'

resolver.resolve("Enrolment", context={"attributes": {"sex": ["Female", "Male"]}}).status
# 'ambiguous'
```

In `bulk()`, a Series or an array has one value for each row, and an empty cell gives that row no filter:

```python
import pandas as pd

df = pd.DataFrame({"indicator": ["Enrolment", "Enrolment"], "sex": ["Male", "Female"]})
results = resolver.bulk(df["indicator"], context={"attributes": {"sex": df["sex"]}})
[row.entity_id for row in results]
# ['custom/m', 'custom/f']
```

`resolve()` raises `ValueError` for a Series or an array. Pass a list to accept any of several values.

With several attributes, a record must pass all of them. Values are compared exactly, so `"female"` and `"Female"` differ. If nothing passes, `result.explain().applied_rules` has the value of a record that the filter left out. An empty value, such as `{"sex": ""}`, is no filter. A record without the attribute does not pass, so the filter also leaves out every record of the bundled data that lacks it.

## Point-in-time filtering with `as_of`

Pass a date to restrict candidates to entities valid on that date. This is a hard filter — an entity outside its `[valid_from, valid_until)` window is dropped before scoring, regardless of score:

```python
from datetime import date

rk.resolve("South Sudan", context={"as_of": date(2000, 1, 1)}).status
# 'no_match' — South Sudan didn't exist until 2011

rk.resolve("South Sudan", context={"as_of": date(2020, 1, 1)}).entity_id
# 'country/SSD'

rk.resolve("USSR", context={"as_of": date(1985, 1, 1)}).entity_id
# 'country/SUN'
```

## Settle an ambiguous result

When resolution stays `AMBIGUOUS`, the repr lists the candidates with their IDs:

```python
r = rk.resolve("Congo")
print(repr(r))
# AMBIGUOUS — candidates:
#   Democratic Republic of the Congo, CD: country/COD (score=0.95)
#   Republic of the Congo, CG: country/COG (score=0.95)
# Pass the ID of the one you mean to entity(). If it is not listed, add context.
```

If you know which one you mean, pass its ID to `entity()`. If you know something about it, such as its country, add that to the context:

```python
rk.entity("country/COG").name
# 'Republic of the Congo'
rk.resolve("Congo", context={"country": "CG"}).entity_id
# 'country/COG'
```

## Next

- [Handle ambiguous matches](handle-ambiguous-matches.md) — `on_ambiguous` options, inspecting candidates, and when to use `"best"` versus a correction map.
- [Clean a DataFrame column](clean-a-dataframe-column.md) — per-row context for bulk resolution, so each row resolves under its own country or filter.
- [API reference — `ResolutionContext`](../reference/api.md#resolutioncontext) — full field list and the `.replace()` method for building context incrementally.
