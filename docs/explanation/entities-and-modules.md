# Entities, modules, and domains

resolvekit resolves text to *entities* — structured records with a stable ID, a
canonical name, and codes across many authority systems. This page explains what
an entity is, how modules organize the data, and how the resolver routes a query
to the right module.

## Entity IDs

Every entity has an `entity_id`, a string that is unique across the modules:

| ID | Where it comes from |
|---|---|
| `country/USA`, `EuropeanUnion` | [Data Commons](https://datacommons.org/). The ID is the dcid, and some have no prefix |
| `undata-geo/G00700300` | UN statistics, as Data Commons publishes them |
| `org/oecd:provider:963` | An OECD donor code. Every donor in `org.institutions` has this form |
| `org/oecd:agency:GBR:1` | An OECD agency code, after the code of its donor |
| `groups/OECD` | resolvekit, for a published country group |

Treat the ID as one string. Read a code with `.code(system)`, not from the ID.

The ID is the stable key you store. Names and codes drift — ISO codes get
reassigned, spellings vary, and romanizations differ — but the entity ID stays
fixed.

When two records turn out to be the same thing, one of them is retired and its ID
is kept in a table with the ID that replaced it. The old ID still works wherever
you pass an ID, and the result has the new one:

```python
import resolvekit as rk

rk.entity("UN_Children_Fund").entity_id  # "org/oecd:provider:963"
```

A record of your own that has the old ID is used first.

## EntityRecord

An `EntityRecord` carries everything resolvekit knows about an entity:

```python
import resolvekit as rk

e = rk.entity("Germany")
e.entity_id      # "country/DEU"
e.canonical_name # "Germany"
e.iso2           # "DE"
e.iso3           # "DEU"
e.flag           # "🇩🇪"
e.code("wikidata")   # "Q183"
e.code("dcid")       # "country/DEU"
e.code("fips104")    # "GM"
e.code("iso_numeric")# "276"
```

The `.codes_dict` property returns every code system as a `{system: value}`
dict. Germany's record contains 50 entries spanning ISO, Wikidata, GND,
VIAF, OpenStreetMap, IOC, and many national library authority IDs:

```python
e.codes_dict
# {
#   'iso3': 'DEU',
#   'iso2': 'DE',
#   'iso_numeric': '276',
#   'dcid': 'country/DEU',
#   'wikidata': 'Q183',
#   'fips104': 'GM',
#   'gndid': '4011882-4',
#   'osmrelationid': '51477',
#   ... (40+ more)
# }
```

Use `.code(system)` when you want one value; use `.codes_dict` when you want
to enumerate what's available. Both return `None` for absent systems rather
than raising.

`.aliases` returns every non-canonical name — multilingual names, endonyms,
exonyms, abbreviations, and historical names — in declaration order:

```python
e.aliases[:5]
# ['Alemanha', 'Alemania', 'Allemagne', 'Bundesrepublik', 'Bundesrepublik Deutschland']
```

You can look up an entity by any code system, not just by name:

```python
rk.entity("DE", from_system="iso2")            # same record
rk.entity("country/TZA", from_system="dcid")   # Tanzania
rk.entity("Q30", from_system="wikidata")       # United States
```

!!! warning "Heads up"
    A code system that no loaded pack has, such as `from_system="is03"`, raises
    `UnknownCodeSystemError`.

## Modules and domains

The data is organized into two layers:

- A **domain** (`geo`, `org`) is the top-level grouping. It maps to a broad
  subject area.
- A **module** is the loadable unit within a domain. Each module covers one
  or more entity types and ships as its own SQLite dataset.

resolvekit ships 16 modules across two domains:

### `geo` — geographic entities

| Module | Entity types | Coverage |
|---|---|---|
| `geo.countries` | `geo.country` | Sovereign states and territories (currently 263 entities) |
| `geo.regions` | `geo.region`, `geo.subregion`, `geo.organization` | UN M.49 sub-regions (Western Africa, Eastern Europe, …), with IDs like `m49/155`, other areas in published statistics, and bodies such as ECOWAS and CARICOM |
| `geo.continents` | `geo.continent` | Continental classifications |
| `geo.continental_unions` | `geo.continental_union`, `geo.organization`, `geo.region` | Bodies with member countries, such as the EU, the UN, NATO and the G20, and published groups of countries, such as the DAC regions, the World Bank income groups and the least developed countries |
| `geo.admin1` | `geo.admin1` | First-level administrative divisions (states, provinces) |
| `geo.admin2` | `geo.admin2` | Second-level (counties, departments) |
| `geo.admin3` | `geo.admin3` | Third-level |
| `geo.admin4` | `geo.admin4` | Fourth-level |
| `geo.admin5` | `geo.admin5` | Fifth-level |
| `geo.cities` | `geo.city` | Cities, towns and villages (327 MB on disk). [Many small towns are missing](#coverage-of-towns) |

About 17,400 places are in an administrative module and in `geo.cities`, because they are both an
area and a city, such as Paris, Munich and Berlin. They have the same ID, names and codes in both.
In `geo.cities` their type is `geo.city`. If both modules are loaded, the place has one record, with
the type of the administrative area. `within()` still lists it for either type.

#### Coverage of towns

The data has most towns with 1,000 people or more, and lacks many smaller ones. The table shows what `resolve()` gives
for the towns of [GeoNames](https://www.geonames.org/) with their country in the context. It uses
all 559 places with a million people or more, and 1,500 random places of each other size.

| People | Right, with `geo.cities` and all `geo.admin*` | Not found | Right, with `geo.cities` only | Not found |
|---|---|---|---|---|
| 1 million or more | 92% | 1% | 91% | 3% |
| 100,000 to 1 million | 86% | 2% | 74% | 17% |
| 15,000 to 100,000 | 85% | 1% | 70% | 19% |
| 5,000 to 15,000 | 85% | 1% | 69% | 19% |
| 1,000 to 5,000 | 84% | 1% | 69% | 18% |
| 500 to 1,000 | 29% | 51% | 7% | 79% |

An answer is right if its coordinates are less than 30 km from the town. In the remaining cases
the name was ambiguous, or the answer was farther away or had no coordinates. Many towns are
stored only as an administrative area, so load `geo.admin1` to `geo.admin5` if you look up towns.

`geo.region` and `geo.subregion` are distinct entity types. A `geo.subregion` is a sub-region of UN M.49. A `geo.region` is another area that the
UN, the World Bank or the OECD uses in its statistics: an aggregate such as "Africa, regional" or
"Least developed countries (LDCs)", a part of a country such as Scotland, or a former territory.
Some parts of a country, such as Scotland, are linked to it. Most other areas have no link to the region that contains them, so use `entity_type="geo.subregion"` in
[containment queries](../how-to/list-entities-in-a-region.md).

### `org` — organizational entities

| Module | Coverage |
|---|---|
| `org.companies` | 498 large companies, about half of them in the United States |
| `org.governments` | 1,224 agencies of the donors in the lists of the OECD, such as JICA and USAID. Bodies outside development aid are missing |
| `org.institutions` | Donors, lenders and international institutions, such as UNICEF, the World Bank and the Gates Foundation |
| `org.political_parties` | 81 political parties of the United States and Puerto Rico, from the list of the Federal Election Commission |
| `org.data_sources` | Statistical data sources and publishers |
| `org.channels` | OECD CRS channels of delivery (446 codes, English and French names). Loads only on request |

`org.institutions` has one record for each organization, with the entity type
`org.institution`. Its codes say what the organization does: `oecd:provider` is
the code of a donor and `wb:ids:counterpart` that of a lender in the World Bank's debt
statistics. The International Organization for Migration (IOM) and the UN Office for
Project Services (UNOPS) have an `oecd:agency` code, because the OECD lists them under
the pooled funds of the UN.

The list of organizations is short. The European Parliament, the European Central Bank, the
UN Security Council and the International Court of Justice are missing, for example, and so
are most companies. Add what your data needs with
[`from_records()` or `augment()`](../how-to/bring-your-own-data.md).

`EntityRecord.country_code` has the country of a city or an administrative area, a company, a
national agency, a party, and a statistics office or another public data source.
That of a company is the country it is registered in, which can differ from that of its head
office: Carnival Corporation is registered in Panama. International bodies and other
data sources have none.

The UN, the EU, NATO, the OECD and other bodies with member countries belong to both
domains. Their records are in `geo.continental_unions` and `geo.regions`, with the types
`geo.organization` and `geo.continental_union`, and `domain="org"` and the type `"org"` find them too. So does
`domain="geo"`. A group of countries that is no body, such as a DAC region or the least developed
countries, has the type `geo.region`, and `domain="org"` does not find it. A resolver that
loads only the `org` modules does not have the bodies. Add their modules:

```python
from resolvekit import Resolver

r = Resolver.from_modules(
    module_ids=["org.institutions", "geo.continental_unions", "geo.regions"]
)
r.resolve_id("NATO", domain="org")  # "groups/NATO"
r.resolve_id("East African Community", domain="org")  # "EastAfricanCommunity"
```

The World Bank and its four institutions with a donor code, IBRD, IDA, IFC and MIGA, are
separate records. The four point to the World Bank with `subsidiary_of`. The European
Union is in `geo.continental_unions`, and is also the record of the European Commission
and of the donor "EU Institutions".

`org.channels` has the entity type `org.channel` and the code system
`oecd:channel`. `Resolver.auto()` leaves it out, because a channel often has the
same name as an institution or an agency. "UNDP" names a channel and an institution. Name it in
`from_modules()` to load it, and pass `prefer_types="org.institution"` to `resolve()` or
`bulk()` to get the institution for such a name. See
[Look up CRS channel codes](../how-to/convert-between-code-systems.md#look-up-crs-channel-codes).

The org domain is bundled and usable offline; examples in these docs lead with
geo, where entity coverage and multilingual matching are strongest. Per-language
names (en, fr, es, de, ru, ja, it, pt, zh, ar, sw) and their aliases are indexed for
countries. Names of organizations and groups are in English, French and Spanish only,
and many have an English name alone; deeper sub-national multilingual coverage is available via the remote
admin and cities packs where applicable.

### Bundled vs remote

The first four geo modules and all six org modules are **bundled**: they ship
inside the wheel and work immediately after `pip install resolvekit`. No
download needed.

`geo.admin1` through `geo.cities` are **remote**: `rk.download()` fetches the data
from a GitHub Release and caches it locally. On a fresh install,
`rk.modules()` shows them as `is_available=False` until you download:

```python
rk.download("geo.admin1")   # one module
rk.download("geo")          # all geo remote modules
```

A downloaded module loads only when you name it, as in
`Resolver.from_modules(module_ids=["geo.countries", "geo.admin1"])`.

!!! note
    `rk.modules()` lists every module with its `distribution`, `is_available`,
    `size_mb`, and `download_size_mb` fields, so you can inspect what's ready
    before you query those packs.

## How the resolver picks a module

The default `Resolver.auto()` loads all bundled modules except `org.channels`.
Each query is looked up in every loaded domain, and the strongest match wins. Your
own records are searched in the same way. Pass `domain="geo"` or `domain="org"` to
search only that domain, or `entity_types` in the context to search the domains
that hold those types. `domain="org"` also finds the
[bodies with member countries](#org-organizational-entities), such as the UN.

```python
rk.resolve_id("United States")  # -> "country/USA"
rk.resolve_id("Bank of Thailand")  # -> "org/oecd:agency:THA:22"
```

There is one exception. The short names of organizations are abbreviations in
capitals, so lowercase and title-case text of up to three letters, such as "in" or
"Aus", is not looked up in the organizations. It is if your own data has it as a
name or a code, or if you pass [organization types](how-resolution-works.md#abbreviations-in-small-letters).

Some donors report aid under the name of the country itself. `"Russia"` resolves
to the country, and the agency follows it in `candidates`.

To load only a subset of modules, use `Resolver.from_modules()`:

```python
from resolvekit import Resolver

r = Resolver.from_modules(module_ids=["geo.countries", "geo.continents"])
r.resolve_id("France")  # "country/FRA"
```

`Resolver.lite()` is a preset that loads the four bundled geo modules only —
`geo.countries`, `geo.regions`, `geo.continents`, `geo.continental_unions` —
for environments where footprint matters:

```python
r = Resolver.lite()
r.domains  # ['geo']
```

## Group membership

`group()` returns the members of a published group, and `groups()` lists the
groups. Both read a catalogue that ships with the package. It records who
publishes each list, its edition, and the dates of each member.

```python
rk.group("EU").countries()    # 27 entity IDs: ['country/AUT', 'country/BEL', ...]
rk.group("EU").contains("France")    # True
rk.groups("Africa")           # one row for each publisher's definition
```

`member_of` links in your own data add groups, or add members to a published
one. For recipes, see
[Work with country groups](../how-to/resolve-group-membership.md).

## What the entity graph powers

The graph drives three features:

- **Containment queries** — `Resolver.within()` walks `contained_in` edges to
  return every entity inside a region, continent, or UN M.49 sub-region; see
  [List entities in a region](../how-to/list-entities-in-a-region.md).
- **Free-text extraction** — `rk.parse()` and `rk.parse_bulk()` scan text and
  link every entity mention to the graph, with a score and character
  offsets; see [Extract entities from text](../how-to/extract-entities-from-text.md).
- **Bring-your-own data** — `Resolver.from_records()` builds a standalone
  resolver from your own records, and `Resolver.augment()` attaches codes or
  attributes to existing entities by joining on a shared code system; see
  [Bring your own data](../how-to/bring-your-own-data.md).

---

**Next**

- [Reference: `Resolver`](../reference/resolver.md) — complete constructor
  options and method signatures.
- [Explanation: How resolution works](how-resolution-works.md) — the pipeline
  from raw text to a scored candidate: normalization, exact match, fuzzy match,
  typo correction, and a score.
