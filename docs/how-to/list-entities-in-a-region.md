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
| `geo.region` | Another area in the statistics of the UN, the World Bank or the OECD | "Africa, regional", "Least developed countries (LDCs)", Scotland |

To list the UN M.49 geographic sub-regions of Africa:

```
['Western Africa', 'Eastern Africa', 'Northern Africa', 'Middle Africa',
 'Southern Africa', 'Sub-Saharan Africa']
```

```python
[e.canonical_name for e in r.within("Africa", entity_type="geo.subregion")]
# IDs: m49/011, m49/014, m49/015, m49/017, m49/018, m49/202
```

`entity_type="geo.region"` gives seven parts of countries, such as Zanzibar and Rodrigues
Island. Few areas of that type have a link to a region.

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

# Edges valid today (default): no CSK, DDR, YUG or SUN
r.within("Europe", entity_type="geo.country", to="iso3")

# Edges valid on a past date: includes Czechoslovakia, East Germany, Yugoslavia
# and the Soviet Union
r.within("Europe", entity_type="geo.country", to="iso3", as_of=date(1980, 1, 1))
```

This matters for containment edges tied to political changes. Most geographic
edges have no validity bounds, so they appear on every date.

Former countries appear in the region where UN statistics placed them, and the last
three in the region of Russia, Serbia and Yemen.

| Former country | Region | Last date returned |
|---|---|---|
| Netherlands Antilles (`ANT`) | Caribbean | 2010-10-09 |
| Czechoslovakia (`CSK`) | Eastern Europe | 1992-12-31 |
| East Germany (`DDR`) | Eastern Europe | 1990-10-02 |
| Yugoslavia (`YUG`) | Southern Europe | 1992-04-26 |
| Soviet Union (`SUN`) | Eastern Europe | 1991-12-25 |
| Serbia and Montenegro (`SCG`) | Southern Europe | 2006-06-02 |
| South Yemen (`YMD`) | Western Asia | 1990-05-21 |

Countries that became independent from one of these, such as Ukraine and Croatia,
also appear before their independence, because data for earlier years often lists
them.

!!! warning "Heads up"
    A list for a past date can therefore hold a former country and its successors. For
    1980, Europe has both the Soviet Union and Ukraine. If your data has a figure for each
    of them, a sum over the list counts the same area twice. Leave out the former
    country or its successors.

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
`country` also accepts the country itself.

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

Pass a `Group` to choose the publisher:

```python
r.within(r.group("Africa", source="OECD"), entity_type="geo.country")   # the OECD's list
r.within("Africa", entity_type="geo.country")                           # UN M.49
```

`within()` keeps the date of the `Group` unless you pass another `as_of`. A group ID such
as `"groups/NATO"` works as text too.

## List every entity of a type

`entities()` lists a type without a region. Most organizations are in no region, so this is how to list them:

```python
r.entities("geo.country", to="iso3")      # ['ABW', 'AFG', 'AGO', ...]
r.entities("org.institution")             # EntityRecords
r.entities("geo.country", as_of="1980-01-01", to="name")
```

## Know what the name of a region means

The name of a region means the group that [`group()`](resolve-group-membership.md) opens. The ID of a region means the entity with that ID and the places linked to it. The two can differ:

```python
len(r.within("North America", entity_type="geo.country"))    # 41, with Central America and the Caribbean
len(r.within("wikidataId/Q49", entity_type="geo.country"))   # 5, Northern America
len(r.within("World", entity_type="geo.country"))            # 251, with Kosovo, Taiwan and the British Antarctic Territory
```

If the region in the data has every member of the group, `within()` uses the region. The region also has the places that the publisher leaves out, and it takes dates before the published list:

```python
"XKX" in r.within("Europe", entity_type="geo.country", to="iso3")   # True, and not in group("Europe")
r.within("Europe", as_of="1980-01-01")                              # links of the region
r.within("World", as_of="1980-01-01")                               # the same, for every continent
r.within("North America", as_of="1980-01-01")                       # GroupCoverageError
```

If several publishers use a name for different countries, `group()` raises `AmbiguousGroupError`. `within()` uses the region with that name, such as the UN's Southern Asia for "South Asia". It raises the same error if no region has any of the countries, as for "Middle East and North Africa" and "MENA". Choose one with a `Group`, such as `r.within(r.group("MENA", source="World Bank"))`.

A name in your own data means your record if a `contained_in` or `member_of` link in your data points to it. If your data has a sales area called "North America", `within("North America")` lists what you linked to that area. A record with nothing linked to it leaves its name to the region or the group.

The name of a country means the country. "America" is also a name of the United States, so `within("America")` lists the places in the United States.

In a resolution context, `parent_ids` takes the ID or the name of a group, a region or a container in your own data, by the same rules. `as_of` sets the date. For a country, `parent_ids` needs the ID, such as `country/USA`. The names "United States" and "America" match nothing there.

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
