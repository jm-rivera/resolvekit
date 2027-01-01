# The entity graph

resolvekit's data isn't a flat code table. Entities are nodes; a small set of typed, time-aware relations connect them. That structure lets the library answer questions a code-conversion library can't — "which countries belonged to the EU on a given date?" or "what geographic region contains France?" — without a network call.

## Nodes and edges

An `EntityRecord` is a node. Relations are edges stored as `(entity_id, relation_type, target_id, valid_from, valid_until)` rows in a SQLite `relations` table, indexed in both directions.

You read edges by iterating `entity.relations`:

```python
import resolvekit as rk

for rel in rk.entity("French Polynesia").relations:
    print(rel.relation_type, rel.target_id, rel.valid_from, rel.valid_until)
```

```
contained_in country/FRA None None
contained_in undata-geo/G00145000 None None
contained_in m49/061 None None
```

French Polynesia is a territory of France, and its UN M.49 subregion is Polynesia. Each edge exposes `.relation_type`, `.target_id`, `.valid_from`, and `.valid_until`.

The edges of a country lead to regions and to other countries. The published groups it belongs to, such as NATO, are not edges. `rk.groups(member="Germany")` lists them.

## Relation types

- **`member_of`**: an entity in your own data belongs to a group. Points from member to group. The bundled packs have none, because the members of published groups are in a catalogue.
- **`contained_in`** — geographic or organizational containment. France is contained in Europe; Europe is contained in the world region hierarchy.
- **`in_country`**: a city or an administrative area points to its country. The downloaded packs have these edges, because the areas in between are in other packs.
- **`part_of`**: an OECD channel of delivery points to its parent channel (`org.channels` module).
- **`subsidiary_of`** — organizational hierarchy: a subsidiary points to its parent.
- **`succeeded_by`**: a closed organization points to the one that took over, and Yugoslavia to Serbia and Montenegro.
- **`shares_code:<system>`**: two records carry the same code, and this one points to the record that a lookup by that code returns. The UNDP organization record points to the UNDP record from UN statistics with `shares_code:oecd:provider`. A channel of delivery that is also a donor points to its provider in the same way.

## Edges have direction

`contained_in` edges point *from* the part *to* the whole. Western Europe has an edge to Europe, and none to its countries:

```python
import resolvekit as rk

[rel.target_id for rel in rk.entity("Western Europe").relations]  # ['wikidataId/Q46']
```

Links are stored on the part. To get what a region contains, call `within()`. To get the members of a group, call `group()`:

```python
rk.group("EU").countries()             # ['country/AUT', 'country/BEL', ...]  (27 entries)
rk.group("EU").countries(to="iso3")    # ['AUT', 'BEL', 'BGR', ...]
```

`group()` reads published groups from a catalogue that records the publisher, the edition and the dates of each member. It adds the `member_of` links in your own data.

## Relations are time-aware

`valid_from` and `valid_until` describe a half-open interval `[valid_from, valid_until)`. Both are ISO date strings or `None`.

Members of a group carry dates too. Germany joined the EU on 1958-01-01. The United Kingdom's membership ended on 2020-01-31:

```python
rk.group("EU", as_of="2018-01-01").contains("United Kingdom")  # True
rk.group("EU", as_of="2025-01-01").contains("United Kingdom")  # False
```

Groups with fixed members, such as "European Union (28 members, 2013–2020)", have no dates, because the group itself describes one period.

`rk.groups()` lists the published groups. For recipes, see [Work with country groups](../how-to/resolve-group-membership.md).

### Entity existence: the `as_of` hard filter

Relation edges aren't the only thing that's time-bounded. Entities themselves carry `[valid_from, valid_until)` windows representing when they existed. When you pass `context=ResolutionContext(as_of=<date>)` to `resolve()`, candidates outside their existence window are dropped before scoring — not penalised, dropped.

```python
from datetime import date
from resolvekit import Resolver, ResolutionContext

r = Resolver.auto()

r.resolve("South Sudan", context=ResolutionContext(as_of=date(2000, 1, 1))).status
# ResolutionStatus.NO_MATCH   (South Sudan did not exist in 2000)

r.resolve("South Sudan", context=ResolutionContext(as_of=date(2020, 1, 1))).entity_id
# 'country/SSD'
```

Without `as_of`, the filter is a no-op — all entities are candidates regardless of temporal validity.

Records of your own have such a window if you name the columns that hold it, with [`valid_from=` and `valid_until=`](../how-to/bring-your-own-data.md#records-with-dates).

With `as_of` on or after the day an organization closed, its `succeeded_by` edge replaces it with the successor. The Overseas Private Investment Corporation (OPIC) gave way to the International Development Finance Corporation on 20 December 2019:

```python
r.resolve("OPIC", to="oecd:agency")                                     # 'USA:22'
r.resolve("OPIC", to="oecd:agency", context={"as_of": "2019-12-19"})   # 'USA:22'
r.resolve("OPIC", to="oecd:agency", context={"as_of": "2019-12-20"})   # 'USA:34'
```

"Yugoslavia" works in the same way. From 27 April 1992 to 2 June 2006 it is `country/SCG`, the Federal Republic of Yugoslavia, later Serbia and Montenegro. "Former Yugoslavia" and "SFR Yugoslavia" stay with the state that ended, so they give no match on those days.

A lookup by exact name or by explicit code (`from_system="oecd:agency"`) follows the edge. Three bundled organizations have one: OPIC, the UK's Department for International Development (DFID), which became part of the Foreign, Commonwealth and Development Office on 2 September 2020, and the Swedish International Development Authority, which became part of Sida on 1 July 1995. That authority was also called "SIDA", but the short name gives only the agency of today, so with an earlier `as_of` it matches nothing.

!!! note
    Coverage is curated for known-clear cases: states that came into existence (South Sudan 2011, Montenegro 2006, Timor-Leste 2002) and states that dissolved (Czechoslovakia, Yugoslavia, Netherlands Antilles). Most entities have no validity window and are always candidates.

## What you can query today

The high-level API covers membership and containment traversal:

| Method | What it does |
|---|---|
| `Resolver.group(name, *, source, as_of)` | One group, with its countries and other members |
| `Resolver.groups(name, *, source, member, as_of)` | The groups with a name, from a publisher, or that a country is in |
| `Resolver.group_of(values, *, source, as_of, from_system)` | The group that holds each value, in one published list |
| `Resolver.within(container, *, entity_type, recursive, max_depth, as_of, to)` | Entities geographically contained in a region |
| `Resolver.related(entity_or_id, *, relation, as_of, to)` | Follow edges to their resolved targets |
| `Resolver.diagnostics.unresolved_relations(entity_or_id, *, relation)` | Edges whose target doesn't resolve in loaded packs |

Call them on `rk.default()` or any `Resolver` instance. `group()`, `groups()` and `group_of()` are also module-level functions.

### Containment traversal: `within`

`within()` reverse-walks `contained_in` edges from a container node, or from the members of a group, and returns every descendant, optionally filtered by type. Without a limit on the depth it follows `in_country` edges too, so a country has its cities when only `geo.countries` and `geo.cities` are loaded.

```python
from resolvekit import Resolver

r = Resolver.auto()  # or Resolver.lite() for country-level geo only

# The six UN M.49 sub-regions of Africa:
[e.canonical_name for e in r.within("Africa", entity_type="geo.subregion")]
# ['Western Africa', 'Eastern Africa', 'Northern Africa', 'Middle Africa',
#  'Southern Africa', 'Sub-Saharan Africa']

# Countries in a specific sub-region, as ISO 3166-1 alpha-3 codes:
r.within("Eastern Africa", entity_type="geo.country", to="iso3")
# ['ATF', 'BDI', 'COM', 'DJI', 'ERI', 'ETH', 'IOT', 'KEN', 'MDG', 'MOZ', 'MUS',
#  'MWI', 'MYT', 'REU', 'RWA', 'SOM', 'SSD', 'SYC', 'TZA', 'UGA', 'ZMB', 'ZWE']

# All countries on a continent:
len(r.within("Africa", entity_type="geo.country", to="iso3"))   # 60
```

`entity_type` filters the output only — intermediate hierarchy nodes are still traversed to reach their descendants. `to=` pivots each result to a scalar code (same mechanism as `related()`).

The container is resolved deterministically: an exact ID, then an exact name or alias, with no fuzzy matching.

A territory is contained in its sovereign's country, but does not inherit that country's regions, unions or statistical groups. `r.within("EU", entity_type="geo.country")` returns the 27 member states, without French Polynesia. Places inside the EU's outermost regions, such as Guadeloupe, have their own link to the EU.

The members of a published group come from the catalogue that `group()` reads, on `as_of` or today. `within()` starts from them and then walks the graph, so `r.within("EU", entity_type="geo.country", as_of="2018-01-01")` returns 28 countries. `parent_ids` in a resolution context uses the same members. The name of a region means the group that `group()` opens, by [the rule of `within()`](../reference/resolver.md#what-the-name-of-a-region-means).

!!! warning "Heads up"
    `within()` returns descendants, not the container node itself. `r.within("Western Europe", entity_type="geo.subregion")` returns `[]` because Western Europe has no sub-region children. To inspect the node, use `r.entity("Western Europe")` — which returns an `EntityRecord` with `entity_id='m49/155'` and `entity_type='geo.subregion'`. To list its countries, use `r.within("Western Europe", entity_type="geo.country")`.

For a complete worked example — iterating M.49 sub-regions, mixing `entity_type` filters, and chaining `within()` with other API calls — see [How-to: List entities in a region](../how-to/list-entities-in-a-region.md).

### UN M.49 sub-regions and `geo.region` — the distinction

The graph carries two distinct entity types that represent supra-country groupings, and they mean different things:

- **`geo.subregion`** — UN M.49 geographic sub-regions (Western Africa, Western Europe, Sub-Saharan Africa, …). IDs use the `m49/` namespace (e.g., `m49/155` for Western Europe). These reflect geographic position. M.49 has no entry for Kosovo, so its place in Southern Europe follows the UN's World Population Prospects 2024.
- **`geo.region`**: other areas in the statistics of the UN, the World Bank and the OECD: aggregates such as "Africa, regional" and "Least developed countries (LDCs)", parts of countries such as Scotland, and former territories.

England, Scotland, Wales, Northern Ireland and some other parts of one country have a `contained_in` link to it and its alpha-2 code in `country_code`. They have no ISO code of their own, so `to="iso3"` gives no value for them:

```python
england = r.entity("England")
england.iso3          # None
england.country_code  # 'GB'
"England" in [e.canonical_name for e in r.within("United Kingdom", entity_type="geo.region")]  # True
r.resolve("England", context={"country": "GB"}).entity_id  # 'undata-geo/G00000920'
```

When you call `r.within("Africa", entity_type="geo.subregion")` you get the M.49 geographic sub-regions. With `entity_type="geo.region"` you get parts of African countries, such as mainland Tanzania, and no aggregates, because those have no link to Africa. To inspect a sub-region node directly:

```python
e = r.entity("Western Europe")
e.entity_id    # 'm49/155'
e.entity_type  # 'geo.subregion'
```

### Traversal: `related`

`related` follows an entity's edges and returns the resolved target entities.
Edges whose `target_id` cannot be looked up in the loaded packs are omitted without a warning, so the list has no `None` entries. It reads stored links only. For the groups of a country, use `groups(member="Germany")`, which covers every publisher.

```python
import resolvekit as rk

# Pass a name, entity ID, or EntityRecord — all three work
parents = rk.default().related("country/DEU", relation="contained_in")
for parent in parents:
    print(parent.canonical_name)
```

```
Western Europe
```

Filter by relation type and date:

```python
from datetime import date

r = rk.default()
# Only contained_in edges active on a given date
r.related("Netherlands Antilles", relation="contained_in", as_of=date(2005, 1, 1), to="name")
# ['Caribbean']
r.related("Netherlands Antilles", relation="contained_in", as_of=date(2018, 1, 1), to="name")
# []
```

For the groups of a country on a date, call `groups()`. A `ResolvekitWarning` names the lists that start after the date:

```python
rk.groups(member="Germany", as_of="2018-01-01")
```

Pivot each resolved entity to a code value with `to=`:

```python
# ISO-3 codes of Germany's containing regions
r.related("country/DEU", relation="contained_in", to="iso3")
# [None]  (Western Europe has no iso3 code)
```

Unknown strings raise `EntityNotFoundError` immediately — no silent empty list:

```python
from resolvekit import EntityNotFoundError

try:
    r.related("NoSuchPlaceXYZ")
except EntityNotFoundError:
    pass
```

### Diagnostics: `unresolved_relations`

`diagnostics.unresolved_relations` returns every edge whose `target_id` doesn't resolve in the current pack set:

```python
r = rk.default()
dangling = r.diagnostics.unresolved_relations("country/DEU", relation="contained_in")
# [] — all of Germany's contained_in targets resolve in the bundled packs
```

Each dict has keys `"relation_type"`, `"target_id"`, `"valid_from"`, `"valid_until"`. All edges are reported regardless of temporal validity — filter on `valid_until` yourself if needed.

### Why some targets are dangling

The `contained_in` edge target is the raw Data Commons parent ID written at build time: `"geoId/06"` (US admin1), `"geoId/06037"` (US admin2), `"zip/90210"` (postal areas). These IDs exist in DC's graph but only appear in the remote admin and cities packs, not the bundled ones. In `rk.default()` (bundled packs only), country `contained_in` edges resolve fully, because the regions pack ships all M.49 sub-region and continent targets. Dangling edges appear when you load an admin pack on its own without loading all the packs its parent edges point to. Its `in_country` edges need only `geo.countries`.

resolvekit is not a general graph database and has no query language. The graph is small, purposeful, and covers the relations that come up most in data work.

??? abstract "Under the hood"
    The `relations` table in each SQLite pack stores `(entity_id, relation_type, target_id, valid_from, valid_until)`. It's indexed in both directions: a forward index (by `entity_id`) for reading an entity's own edges, and a reverse index (by `target_id`) for finding what points to it. Edges are built at pack-build time from curated YAML source files; there's no runtime graph construction.

## Next

[Reference: `Resolver`](../reference/resolver.md) has the signatures and parameters of `group`, `groups`, `group_of`, and `within`.

[How-to: Work with country groups](../how-to/resolve-group-membership.md): choosing a publisher, looking up a past date, and getting codes.

[How-to: List entities in a region](../how-to/list-entities-in-a-region.md) — `within()` recipes, UN M.49 sub-region traversal, and mixing `entity_type` filters.
