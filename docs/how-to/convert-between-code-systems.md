# How to convert between code systems

Convert country names to ISO codes, flags, Data Commons IDs, and back — using
`rk.resolve()`, `rk.bulk()`, and `rk.entity()`.

## Quick reference table

| Input | `from_system` | `to` | Output |
|-------|---------------|------|--------|
| `"Germany"` | *(auto)* | `"iso3"` | `"DEU"` |
| `"United States"` | *(auto)* | `"iso3"` | `"USA"` |
| `"Brasil"` | *(auto)* | `"iso3"` | `"BRA"` |
| `"DE"` | `"iso2"` | `"name"` | `"Germany"` |
| `"JP"` | `"iso2"` | `"name"` | `"Japan"` |
| `"Japan"` | *(auto)* | `"flag"` | `"🇯🇵"` |
| `"Tanzania"` | *(auto)* | `"dcid"` | `"country/TZA"` |
| *(default_to="iso3")* | *(auto)* | *(omitted)* | `"ESP"` |
| `"France"` | *(auto)* | `"name:fr"` | `"France"` |
| `"Spain"` | *(auto)* | `"name:es"` | `"España"` |
| `"302"` | `"oecd:provider"` | `"oecd:dotstat"` | `"USA"` |
| `"USA"` | `"oecd:dotstat"` | `"oecd:provider"` | `"302"` |
| `default_to=["iso3","name"]` | *(chain)* | *(omitted)* | first non-missing value |

## Single values

`rk.resolve(text, to=...)` returns the pivot value directly when `to` is set.

```python
import resolvekit as rk

rk.resolve("Germany", to="iso3")   # "DEU"
rk.resolve("Germany", to="iso2")   # "DE"
rk.resolve("Germany", to="flag")   # "🇩🇪"
rk.resolve("Tanzania", to="dcid")  # "country/TZA"
```

The `to` parameter accepts any code system the loaded packs carry — the same open-ended set as `from_system` — and any attribute in the loaded data. Common values: `"iso3"`, `"iso2"`, `"name"`, `"flag"`, `"aliases"`, `"dcid"`, `"iso_numeric"`, `"wikidata"`. Pass an unknown one and it raises `UnknownCodeSystemError`. (The same typo in `Resolver.auto(default_to=...)` or `rk.to(...)` raises the sibling `UnknownOutputError` instead — those paths validate the whole output spec, not just a code system. Catch `ResolverError` to cover both.)

`"aliases"` returns a list of multilingual names:

```python
rk.resolve("Germany", to="aliases")
# ['Alemanha', 'Alemania', 'Allemagne', 'Bundesrepublik',
#  'Bundesrepublik Deutschland', 'Deutschland', ...]
```

## Forcing the input system

By default resolvekit auto-detects whether the input is a name, ISO code, or
other identifier. When your input column contains codes that could be ambiguous
(two-letter codes especially), use `from_system` to pin the interpretation.

Scalar calls, output views and batches use the same pack rules when you omit
`from_system`. Changing `to=` or adding a row to a batch leaves the input
interpretation the same. If an earlier release converted a code-shaped column
automatically, pass the column's known system explicitly:

```python
rk.bulk(values=["us", "NA", "ca"], from_system="iso2", to="iso3")
# ["USA", "NAM", "CAN"]
```

`"NA"` is a missing marker for implicit geography lookup. Declaring
`from_system="iso2"` interprets the literal code as Namibia. Actual nulls still
remain null. Explicit inputs are checked against the requested domain and any
hard constraints. They cannot fall back to a name match.

ISO numeric codes have three digits. A column of integers loses the leading
zeros, and the short form can be another country's code in another system. `76`
is Brazil in ISO 3166 and Norway in the railway codes. Such a value is
ambiguous, so name the system:

```python
rk.bulk(values=[76, 840], to="iso3")
# [None, "USA"]
rk.bulk(values=[76, 840], from_system="iso_numeric", to="iso3")
# ["BRA", "USA"]
```

Auto-detection is deliberately case-sensitive for codes: `"US"` resolves as an
ISO code, but `"us"` does not — lowercase two- and three-letter strings are
indistinguishable from ordinary words (`"in"`, `"it"`, `"no"`), so treating
them as codes would mis-resolve real text. Once you declare intent with
`from_system`, case no longer matters: `from_system="iso2"` accepts `"us"`,
`"Us"`, and `"US"` alike.

```python
rk.resolve("DE", from_system="iso2", to="iso3")  # "DEU"
rk.resolve("DE", from_system="iso2", to="name")  # "Germany"
rk.resolve("US", from_system="iso2", to="iso3")  # "USA"

# Start from a Data Commons ID
rk.resolve("country/DEU", from_system="dcid", to="name")  # "Germany"
```

`from_system` accepts **any code system the loaded packs carry**, not a fixed
list — pass an unknown one and it raises `UnknownCodeSystemError`. The ones
you'll reach for are `"iso2"`, `"iso3"`, `"iso_numeric"`, `"dcid"`, and
`"wikidata"`. The data also carries authority IDs like `"fips104"`,
`"ioccountrycode"`, `"gndid"`, `"viafid"`, and `"osmrelationid"`. For the full
set on your install (50+ systems with the default geo + org packs), call
`rk.default().code_systems()`.

## Converting a whole column

`rk.bulk()` takes a list, pandas Series, or polars Series and returns the same
shape. Unresolved values come back as `None`.

```python
import pandas as pd
import resolvekit as rk

country_names = pd.Series(["Germany", "United States", "Cote dIvoire", "Brasil", "South Korea"])
rk.bulk(values=country_names, to="iso3")
# 0    DEU
# 1    USA
# 2    CIV
# 3    BRA
# 4    KOR
# dtype: object
```

Converting a column of ISO 2-letter codes:

```python
iso2_codes = pd.Series(["US", "DE", "FR", "JP", "GB"])
rk.bulk(values=iso2_codes, from_system="iso2", to="iso3")
# 0    USA
# 1    DEU
# 2    FRA
# 3    JPN
# 4    GBR
# dtype: object
```

### Handling unresolved rows

By default, unresolved rows produce `None`. Use `fill_value` to write a string in
the rows without a match. Ambiguous and empty rows keep `None`:

```python
rk.bulk(values=pd.Series(["Germany", "zzznotacountry", "France"]), to="iso3")
# 0     DEU
# 1    None
# 2     FRA
# dtype: object

rk.bulk(values=pd.Series(["Germany", "zzznotacountry", "France"]), to="iso3", fill_value="UNKNOWN")
# 0        DEU
# 1    UNKNOWN
# 2        FRA
# dtype: object
```

## Joining against Data Commons

The `"dcid"` pivot produces the Data Commons entity ID, which is the canonical
key for joining against Data Commons datasets.

```python
rk.resolve("Tanzania", to="dcid")  # "country/TZA"
rk.resolve("France", to="dcid")    # "country/FRA"
```

For countries, the `dcid` has the form `country/<ISO3>`. Use `rk.bulk()` to
create a join key column:

```python
df["dcid"] = rk.bulk(values=df["country_name"], to="dcid")
```

## Convert OECD DAC codes (old ↔ new)

In 2024 the OECD retired OECD.Stat for the Data Explorer platform and changed how
DAC providers (donors) and recipients are identified: the old numeric DAC codes
(the United States was `302`, Germany `5`) gave way to Data Explorer codes — ISO3
for countries, and structured codes such as `1UN001` or `5WB001` for multilateral
providers and aggregates. Data and code built against one scheme need to convert
to the other.

resolvekit carries both, as three separate code systems:

| System | Scheme | Example (United States) |
|--------|--------|-------------------------|
| `oecd:provider` | legacy OECD.Stat donor code, also carried by multilateral organizations in the org packs | `"302"` |
| `oecd:recipient` | legacy OECD.Stat recipient code | — |
| `oecd:dotstat` | OECD Data Explorer code | `"USA"` |

Convert in either direction by naming the systems explicitly:

```python
# Legacy numeric DAC code -> new Data Explorer code
rk.resolve("302", from_system="oecd:provider", to="oecd:dotstat")   # "USA"
rk.resolve("730", from_system="oecd:recipient", to="oecd:dotstat")  # "CHN"

# New Data Explorer code -> legacy numeric
rk.resolve("USA", from_system="oecd:dotstat", to="oecd:provider")   # "302"

# Either OECD code -> a name, ISO3, or any other system
rk.resolve("5", from_system="oecd:provider", to="name")             # "Germany"
```

Graduated recipients are covered too. The OECD's live codelist publishes only
currently-active codes, but old ODA data references countries and territories
that have since left the recipient list. resolvekit retains those historical
recipient codes so the old data still translates:

```python
rk.resolve("376", from_system="oecd:recipient", to="oecd:dotstat")  # "AIA" (Anguilla)
rk.resolve("735", from_system="oecd:recipient", to="name")          # "Hong Kong"
```

`oecd:dotstat` is present on provider and recipient entities — countries, the
region and multilateral aggregates, and the multilateral providers (World Bank,
UN agencies, regional development banks). It is not on channel-of-delivery or
agency entities, which the OECD feed does not assign a Data Explorer code.

!!! note "Reused recipient code (361)"
    One numeric recipient code has been reused across entities: `361` was
    Netherlands Antilles until its 2010 dissolution and is Sint Maarten today.
    `from_system="oecd:recipient"` resolves `361` to Sint Maarten; the
    Netherlands Antilles reading of pre-2011 data is not separately resolvable,
    since disambiguating by year would need date-scoped codes (not yet
    implemented). States that dissolved before the OECD's 1996 codelist
    (USSR, Yugoslavia, Czechoslovakia, …) never had a numeric recipient code.
    Graduated territories whose codes were not reused (Anguilla, Aruba,
    Hong Kong, …) are present today.

!!! note
    `oecd:dotstat` is a separate system from `iso3` even though the two are equal
    for most countries. They diverge where it matters: Kosovo is `XKX` in ISO3 but
    `XKV` in the Data Explorer, and the region and multilateral aggregates
    (`1UN001`, `5WB001`, `LDC`, …) have a Data Explorer code but no ISO3 at all.
    Because it coincides with `iso3` for sovereign countries, `oecd:dotstat` is
    excluded from input auto-detection — reach it only through an explicit
    `from_system="oecd:dotstat"` or `to="oecd:dotstat"`.

## Look up CRS channel codes

The `org.channels` module holds the OECD's channels of delivery, the codes that
say who implements an aid activity. `Resolver.auto()` does not load it, so name it
with the other modules you need. Include `org.providers` to look up provider codes
in the same resolver:

```python
from resolvekit import Resolver

r = Resolver.from_modules(
    module_ids=["geo.countries", "org.providers", "org.channels"]
)
r.resolve("Médecins Sans Frontières", to="oecd:channel")             # "21029"
r.resolve("41114", from_system="oecd:channel", to="name")            # "United Nations Development Programme"
r.resolve("41114", from_system="oecd:channel", to="oecd:provider")   # "959"
```

A channel can have the same name as an institution, which makes the name
ambiguous. `prefer_types` picks the channel:

```python
r.resolve("UNDP", to="oecd:channel", prefer_types="org.channel")     # "41114"
```

Each channel points to its parent category with a `part_of` relation:

```python
[(e.relation_type, e.target_id) for e in r.entity("org/oecd:channel:41114").relations]
# [('part_of', 'org/oecd:channel:41100'), ('shares_code:oecd:provider', 'UNDP'),
#  ('shares_code:oecd:provider', 'undata-geo/G00601500')]
```

The 26 channels that are also donors carry an `oecd:provider` code. Asking any
other channel for one raises `UnknownCodeSystemError`. The code belongs to
the organization or, for some, to the UN statistics record behind it, and a lookup
returns that record. It returns the channel only when neither is loaded. Code 918
belongs to the European Union, a geographic record, so with `domain="org"` it
returns the European Development Fund channel. Leave `domain` out to get the
European Union.

## Getting a numeric code

The ISO numeric code is the `iso_numeric` system. `"numeric"` is a short form of it:

```python
rk.resolve("Germany", to="iso_numeric")  # "276"
rk.resolve("Germany", to="numeric")      # "276"
```

!!! note
    `codes_dict` contains every known code for an entity — ISO, FIPS, Wikidata,
    Data Commons, and many library-specific IDs. For Germany it currently
    carries over 40 entries. Use `rk.entity(name).codes_dict` to inspect what's
    available.

## Set a default output system

Pass `default_to=` once at construction so every subsequent call returns that
system without a per-call `to=`:

```python
import resolvekit as rk

resolver = rk.Resolver.auto(default_to="iso3")
resolver.resolve("Spain")    # "ESP"
resolver.resolve("France")   # "FRA"
resolver.resolve("Japan")    # "JPN"
```

For module-level code (notebooks, scripts), bind a view with `rk.to()`, as
described below. `rk.configure()` does not set an output.

!!! note
    `resolve_id` always returns the DCID-style entity ID regardless of any
    `default_to`. `resolver.resolve_id("Spain")` → `"country/ESP"`, not
    `"ESP"`.

## Bind a view without global state

`rk.to()` returns an `OutputView` — a lightweight wrapper around the default
resolver that always applies one fixed output spec. Calls through the view don't
affect any global setting:

```python
import resolvekit as rk

iso3 = rk.to("iso3")
iso3.resolve("Spain")   # "ESP"
iso3.resolve("France")  # "FRA"

import pandas as pd
names = pd.Series(["Spain", "France", "Germany"])
iso3.bulk(values=names)
# 0    ESP
# 1    FRA
# 2    DEU
# dtype: object
```

On a custom `Resolver`, use `resolver.to(...)` directly:

```python
resolver = rk.Resolver.auto()
iso3 = resolver.to("iso3")
iso3.resolve("Japan")  # "JPN"
```

`resolve_id` on an `OutputView` returns the entity ID, not the pivoted value:

```python
iso3.resolve_id("Spain")   # "country/ESP"
iso3.resolve("Spain")      # "ESP"
```

## Fall back when a code is missing

Not every entity has every code. Org entities lack ISO codes entirely. Pass a
list to `default_to` to walk a fallback chain — resolvekit returns the first
value that exists:

```python
resolver = rk.Resolver.auto(default_to=["iso3", "name"])

resolver.resolve("France")   # "FRA"  (iso3 present — first link wins)
resolver.resolve("World Bank")   # "World Bank"  (no iso3 — falls back to name)
```

Or with `rk.to()` for module-level use:

```python
rk.to(["iso3", "name"]).resolve("World Bank")   # "World Bank"
```

Control what happens when an entity has no value for the output, or for any
name in the chain, with `on_missing`:

| `on_missing` | scalar `resolve` / `snap` | `bulk` |
|---|---|---|
| `"auto"` (default) | raises `OutputMissingError` | `None` per row + `UserWarning` |
| `"raise"` | raises `OutputMissingError` | raises on first miss |
| `"null"` | returns `None` | `None` per row, no warning |

```python
# Suppress the warning for bulk — get None silently on misses
resolver = rk.Resolver.auto(default_to="iso3", on_missing="null")
```

`on_missing` on a resolver applies to its `default_to`. A per-call `to=` always
follows `"auto"`, and `bulk()` takes its own `on_missing=`. `bulk()` with a single
name in `to=` gives `None` per row without the warning. To get `None` for one
value, use a view:

```python
rk.resolve("Kosovo", to="numeric")                       # raises OutputMissingError
rk.to("numeric", on_missing="null").resolve("Kosovo")    # None
rk.bulk(values=["Kosovo", "France"], to="numeric")       # [None, "250"]
```

!!! warning "Heads up"
    `"auto"` raises for scalar `resolve()` and `snap()`, but returns `None` with
    a `UserWarning` for `bulk()`. If your bulk output has an unexpected empty
    column, check for a `UserWarning` from the output chain.

## Output names in a language

`"name"` returns the canonical English display name. Append a language code to
select a localized variant:

```python
import resolvekit as rk

rk.resolve("Germany", to="name")     # "Germany"  (canonical)
rk.resolve("Germany", to="name:fr")  # "Allemagne"
rk.resolve("Spain", to="name:es")    # "España"
rk.resolve("Japan", to="name:ja")    # "日本"
rk.resolve("China", to="name:zh")    # "中国"
rk.resolve("Brazil", to="name:pt")   # "Brasil"
```

The bundled data has country names in eleven languages: `en`, `fr`, `es`, `de`,
`ru`, `ja`, `it`, `pt`, `zh`, `ar`, `sw`.

The grammar also accepts `name:<kind>` (`canonical`, `alias`, `endonym`,
`exonym`, `acronym`) for packs that carry those name kinds; the bundled packs
currently provide canonical names, per-language names, and aliases.

The name grammar works on per-call `to=` and `EntityRecord.to()` as well as
`default_to=` and `rk.to()`:

```python
rk.resolve("Germany", to="name:fr")   # "Allemagne"  (per-call)

entity = rk.entity("Germany")
entity.to("name:fr")                  # "Allemagne"  (entity-level)
```

When an entity lacks the requested language variant, `EntityRecord.to()` returns
`None`. The other calls follow [`on_missing`](#fall-back-when-a-code-is-missing),
so `resolve()` raises `OutputMissingError`. To provide a fallback, pass a list of names to `to=`,
`default_to=` or `rk.to()`. `resolve()` and `bulk()` accept the list:

```python
# French name if available, canonical English otherwise
resolver = rk.Resolver.auto(default_to=["name:fr", "name"])
resolver.resolve("Germany")  # "Allemagne"  (French name present)
resolver.resolve("ASEAN")    # "Association of Southeast Asian Nations"  (no French name — falls back)

rk.resolve("Germany", to=["name:fr", "name"])  # "Allemagne"  (per-call)
```

## As of v0.1

The `to` pivots shown here are available on all bundled modules (`geo.countries`
and the rest of the bundled pack). Remote packs (admin-level geo, cities) expose
the same API once you download them and name them in `Resolver.from_modules()`.

---

## Next

- If your input is free text rather than clean names or codes, start with [Extract entities from text](extract-entities-from-text.md) — `rk.parse()` links mentions to the same code systems shown here.
- [API reference](../reference/api.md) — full parameter listing for
  `resolve()`, `bulk()`, and `entity()`.
- [Explanation: entities and modules](../explanation/entities-and-modules.md) —
  what an entity ID is, how modules are structured, and why the code systems
  work the way they do.
