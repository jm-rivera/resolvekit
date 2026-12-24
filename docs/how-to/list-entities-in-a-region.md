# How to list the entities in a region

Use `Resolver.within()` to enumerate what a geographic region contains — countries
in a continent, UN M.49 sub-regions in Africa, or any other containment relationship
in the knowledge graph.

## List countries in a continent

```
['ATF', 'BDI', 'COM', 'DJI', 'ERI', 'ETH', 'IOT', 'KEN', 'MDG', 'MOZ', 'MUS',
 'MWI', 'MYT', 'REU', 'RWA', 'SOM', 'SSD', 'SYC', 'TZA', 'UGA', 'ZMB', 'ZWE']
```

```python
from resolvekit import Resolver

r = Resolver.auto()   # or Resolver.lite() for country-level geo only

r.within("Eastern Africa", entity_type="geo.country", to="iso3")
```

Pass `to="iso3"` to get a flat list of ISO 3166-1 alpha-3 codes instead of
`EntityRecord` objects. `entity_type="geo.country"` filters the output to
`geo.country` entities (including territories and dependencies, not just UN member states);
intermediate sub-regions are still traversed to reach them.

For a full continent, Africa yields 60 countries:

```python
len(r.within("Africa", entity_type="geo.country", to="iso3"))   # 60
```

## Distinguish geo.region from geo.subregion

This is the most common source of confusion.

| Type | What it means | Example entities |
|---|---|---|
| `geo.subregion` | UN M.49 geographic sub-region | Western Africa, Eastern Africa, Sub-Saharan Africa |
| `geo.region` | OECD DAC development/statistical aggregate | "South of Sahara, regional", "Africa, regional" |

To list the UN M.49 geographic sub-regions of Africa:

```
['Western Africa', 'Eastern Africa', 'Northern Africa', 'Middle Africa',
 'Southern Africa', 'Sub-Saharan Africa']
```

```python
[e.canonical_name for e in r.within("Africa", entity_type="geo.subregion")]
# IDs: m49/011, m49/014, m49/015, m49/017, m49/018, m49/202
```

`entity_type="geo.region"` would return OECD DAC development aggregates instead — statistical
groupings like "Africa, regional" or "South of Sahara, regional". If you want geographic
subdivisions of Africa, always use `"geo.subregion"`.

## Get the sub-region node itself

!!! warning "Heads up"
    `within(node, ...)` returns what's **inside** the node, not the node itself.
    `within("Western Europe", entity_type="geo.subregion")` returns `[]` because
    Western Europe (`m49/155`) has no sub-region children — it IS a sub-region leaf.
    To get the node, call `entity()` directly:

    ```python
    e = r.entity("Western Europe")
    # EntityRecord, entity_id='m49/155', entity_type='geo.subregion'
    ```

    Then call `within("Western Europe", entity_type="geo.country")` to get its countries.

## Control traversal depth

By default `within()` walks the full containment graph (transitive). Two parameters
let you limit the descent:

```python
# Direct children only — equivalent to max_depth=1
r.within("Africa", entity_type="geo.subregion", recursive=False)

# Explicit hop limit
r.within("Africa", entity_type="geo.country", max_depth=2)
```

`recursive=False` and `max_depth=1` are equivalent. Use `max_depth` when you want
more than one hop but not unbounded traversal.

## Return EntityRecords instead of codes

Omit `to=` to get `EntityRecord` objects. You can then inspect any attribute:

```python
records = r.within("Eastern Africa", entity_type="geo.country")
for e in records:
    print(e.entity_id, e.canonical_name)
# country/ATF French Southern Territories
# country/BDI Burundi
# ...
```

`to=` pivots each record to a scalar code via `EntityRecord.to(to)`. Entities that
don't carry the requested code yield `None`, so pair `to=` with `entity_type=` to
keep the list aligned.

## Query as of a point in time

`within()` accepts `as_of` as a `datetime.date` or an ISO date string. As with
`group()`, `as_of=None` (the default) means today, so the result lists current
members only.

```python
from datetime import date

# Edges valid today (default): no CSK, DDR or YUG
r.within("Europe", entity_type="geo.country", to="iso3")

# Edges valid on a past date: includes Czechoslovakia, East Germany and Yugoslavia
r.within("Europe", entity_type="geo.country", to="iso3", as_of=date(1980, 1, 1))
```

This matters for containment edges tied to political changes. Most geographic
edges have no validity bounds, so they appear on every date.

Former countries appear in the region where UN statistics placed them.

| Former country | Region | Last date returned |
|---|---|---|
| Netherlands Antilles (`ANT`) | Caribbean | 2010-10-09 |
| Czechoslovakia (`CSK`) | Eastern Europe | 1992-12-31 |
| East Germany (`DDR`) | Eastern Europe | 1990-10-02 |
| Yugoslavia (`YUG`) | Southern Europe | 1992-04-26 |

!!! note
    UN M.49 has no entry for Kosovo. resolvekit places `country/XKS` in Southern
    Europe, following the UN's World Population Prospects 2024. The edge has no
    validity dates.

## Know how territories are placed

A territory is within its sovereign's country and within its own geographic
region. It does not inherit the sovereign's regions, unions or statistical
groups.

```python
"PYF" in r.within("France", entity_type="geo.country", to="iso3")      # True
"PYF" in r.within("Polynesia", entity_type="geo.country", to="iso3")   # True
"PYF" in r.within("EU", entity_type="geo.country", to="iso3")          # False

len(r.within("EU", entity_type="geo.country"))   # 27
```

`parent_ids` and `country` in a resolution context follow the same rule, so
"French Polynesia" does not match when `parent_ids` holds only the EU.

Guadeloupe, Martinique, French Guiana, Réunion, Mayotte and Saint Martin are
part of the EU but are not member states, so they are not among the 27. With
admin or city packs loaded, the places inside them are within the EU.

## List the places in a country group

A [country group](resolve-group-membership.md) such as the EU contains its members and
the places inside them. The members are those on `as_of`, or today:

```python
len(r.within("EU", entity_type="geo.country"))                           # 27
len(r.within("EU", entity_type="geo.country", as_of=date(2018, 1, 1)))   # 28
```

A date before the published list starts raises `GroupCoverageError`, as in `group()`.

Pass a `Group` to choose the publisher. The name of a region, such as "Africa", always
means its UN M.49 geography:

```python
r.within(r.group("Africa", source="OECD"), entity_type="geo.country")   # the OECD's list
r.within("Africa", entity_type="geo.country")                           # UN M.49 geography
```

`within()` keeps the date of the `Group` unless you pass another `as_of`. A group ID such
as `"groups/NATO"` works as text too.

In a resolution context, `parent_ids` takes the ID of a group and `as_of` its date:

```python
r.resolve("United Kingdom", context={"parent_ids": ["EuropeanUnion"], "as_of": "2018-01-01"})
```

## Use within() at module level

`within()` is a `Resolver` method — there is no module-level `rk.within()`.

```python
import resolvekit as rk

# Use rk.default() to access the shared singleton:
rk.default().within("Africa", entity_type="geo.country", to="iso3")
```

`rk.default()` is equivalent to `Resolver.auto()` but reuses the already-loaded
singleton. You can also construct a geo-only resolver with `Resolver.lite()`, which
loads only country-level bundles and is faster to initialise:

```python
from resolvekit import Resolver

r = Resolver.lite()
r.within("Africa", entity_type="geo.subregion")
```

## Next

- [Resolver reference](../reference/resolver.md) — full parameter listing for `within()`.
- [Explanation: knowledge graph](../explanation/knowledge-graph.md) — how geographic
  containment and M.49 hierarchies are modelled.
- [Work with country groups](../how-to/resolve-group-membership.md): `group()`, `groups()`, and
  fixed groups like EU28 and G8.
