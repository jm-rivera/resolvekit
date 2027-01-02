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
| `"France"` | *(auto)* | `"name:fr"` | `"France"` |
| `"Spain"` | *(auto)* | `"name:es"` | `"España"` |
| `"302"` | `"oecd:provider"` | `"oecd:dotstat"` | `"USA"` |
| `"USA"` | `"oecd:dotstat"` | `"oecd:provider"` | `"302"` |
| `"World Bank"` | *(auto)* | `["iso3", "name"]` | `"World Bank"` |

## Single values

`rk.resolve(text, to=...)` returns the pivot value directly when `to` is set.

```python
import resolvekit as rk

rk.resolve("Germany", to="iso3")   # "DEU"
rk.resolve("Germany", to="iso2")   # "DE"
rk.resolve("Germany", to="flag")   # "🇩🇪"
rk.resolve("Tanzania", to="dcid")  # "country/TZA"
```

The `to` parameter accepts any code system the loaded packs carry — the same open-ended set as `from_system` — and any attribute in the loaded data. Common values: `"iso3"`, `"iso2"`, `"name"`, `"flag"`, `"aliases"`, `"dcid"`, `"iso_numeric"`, `"m49"`, `"wikidata"`. An unknown name raises `UnknownOutputError` before any lookup, in every call that takes `to=`, and the hint gives the nearest name. If your own data has a `flag` or `numeric` column, [`to=` returns that column](bring-your-own-data.md) in place of the built-in one.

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
rk.bulk(["us", "NA", "ca"], from_system="iso2", to="iso3")
# ["USA", "NAM", "CAN"]
```

`"NA"` is a missing marker for implicit geography lookup. Declaring
`from_system="iso2"` interprets the literal code as Namibia. Actual nulls still
remain null. Explicit inputs are checked against the requested domain and any
hard constraints. They cannot fall back to a name match.

A number matches no country unless you name its system, because several lists use
the same numbers. 112 is Belarus in ISO 3166 and the United Kingdom for the IMF.
With the system, the zeros in front do not matter:

```python
rk.bulk([76, 840], to="iso3")
# [None, None]
rk.bulk([76, 840], from_system="iso_numeric", to="iso3")
# ["BRA", "USA"]
```

The codes of [your own records](bring-your-own-data.md) match without `from_system`,
also if they are numbers. Codes that you add to countries and other places do so only
as `iso_numeric` or in a system that is read without `from_system`. Calls without `from_system`, such as `snap()` and
`suggest()`, need a name or an ID. `rk.resolve_id(840, from_system="iso_numeric")`
gives the ID.

Auto-detection is deliberately case-sensitive for codes: `"US"` resolves as an
ISO code, but `"us"` does not — lowercase two- and three-letter strings are
indistinguishable from ordinary words (`"in"`, `"it"`, `"no"`), so treating
them as codes would mis-resolve real text. Once you declare intent with
`from_system`, or with [entity types](../explanation/how-resolution-works.md#abbreviations-in-small-letters), case no longer matters: `from_system="iso2"` accepts `"us"`,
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
you'll reach for are `"iso2"`, `"iso3"`, `"iso_numeric"`, `"m49"`,
`"dcid"`, and `"wikidata"`. The data also carries authority IDs like `"fips104"`,
`"ioccountrycode"`, `"gndid"`, `"viafid"`, and `"osmrelationid"`. For the full
set on your install (50+ systems with the default geo + org packs), call
`rk.default().code_systems()`.

Without `from_system`, these codes of countries are read: ISO 3166-1 codes of two and three letters, Olympic codes, and IDs of Data Commons, UNdata and Wikidata. These need their system:

| System | Codes | Example |
| --- | --- | --- |
| `"iso_numeric"`, `"m49"` | ISO 3166-1 and UN M.49 numbers | "840", the United States |
| `"fips104"` | FIPS 10-4 | "SW", Sweden |
| `"itulettercode"` | Radio (ITU) | "ARS", Saudi Arabia |
| `"uicnumericalcountrycode"`, `"uicalphabeticalcountrycode"` | Railways (UIC) | "76", Norway |
| `"gs1countrycode"` | Barcodes (GS1) | "625", Jordan |
| `"oecd:provider"`, `"oecd:recipient"` | OECD donors and recipients | "625", Afghanistan, as a recipient |

Olympic codes such as "GER" and "SUI" match without `from_system`. Two of them, "BUR" and "CHI", are left out, because ISO or the publisher of a bundled list uses the code for another place: "BUR" was the ISO code of Burma and is the Olympic code of Burkina Faso, and "CHI" is the World Bank's code for the Channel Islands and the Olympic code of Chile. They give no match without `from_system="ioccountrycode"`, unless your own data has the text as a name or code. "ROC" is short for the Republic of China, and was the code of the Russian team at the Olympic Games of 2020 and 2022. It gives no match, with Taiwan as the candidate. "Taiwan (ROC)" and "R.O.C." match. "ANT" is ambiguous. It is the Olympic code of Antigua and Barbuda, and was the ISO code of the Netherlands Antilles. "BRN" is read as the ISO code of Brunei, and is the Olympic code of Bahrain. If a column holds ISO codes only, pass `from_system="iso3"`, so that no Olympic code is read.

ISO 3166 has no code for Kosovo. The data has the codes that publishers use for it, `XK` and `XKX`, from the range that ISO leaves to users. `to="iso2"` gives "XK" and `to="iso3"` gives "XKX". The World Bank uses `XKX`, and the OECD uses `XKV`.

### Codes that match no country

Some publishers have codes that resolvekit does not have. Change them before you convert the column:

| Codes | Example | What to do |
| --- | --- | --- |
| Place codes of humanitarian data (P-codes) | "SD01", "SY02", "AF0101" | Many countries' codes start with the ISO 3166-1 alpha-2 code. For these, convert the first two letters with `from_system="iso2"`. |
| Numbers of UN Comtrade that differ from ISO 3166 | "842" for the United States | Replace 251 with 250 (France), 579 with 578 (Norway), 699 with 356 (India), 757 with 756 (Switzerland), and 842 with 840 (United States). 490 is "Other Asia, nes", which is no country in ISO 3166. |
| Codes of the IMF | "112" for the United Kingdom | Convert the names of the countries, which the IMF's tables have beside the codes. |
| Codes of Eurostat | "EL" for Greece | Replace "EL" with "GR". "UK" is read as the United Kingdom, but not with `from_system="iso2"`. For that, replace it with "GB". |

```python
rk.bulk([code[:2] for code in ["SD01", "SY02", "AF0101"]], from_system="iso2", to="iso3")
# ["SDN", "SYR", "AFG"]
```

## Converting a whole column

`rk.bulk()` takes a list, pandas Series, or polars Series and returns the same
shape. Unresolved values come back as `None`, and as NaN or `pandas.NA` in pandas.

```python
import pandas as pd
import resolvekit as rk

country_names = pd.Series(["Germany", "United States", "Cote dIvoire", "Brasil", "South Korea"])
rk.bulk(country_names, to="iso3")
# 0    DEU
# 1    USA
# 2    CIV
# 3    BRA
# 4    KOR
# dtype: str
```

Converting a column of ISO 2-letter codes:

```python
iso2_codes = pd.Series(["US", "DE", "FR", "JP", "GB"])
rk.bulk(iso2_codes, from_system="iso2", to="iso3")
# 0    USA
# 1    DEU
# 2    FRA
# 3    JPN
# 4    GBR
# dtype: str
```

### Handling unresolved rows

By default, unresolved rows produce `None`, and one `ResolvekitWarning` counts
them by cause. Use `fill_value` to write a string in these rows. Empty rows keep
`None`:

```python
rk.bulk(pd.Series(["Germany", "zzznotacountry", "France"]), to="iso3")
# 0    DEU
# 1    NaN
# 2    FRA
# dtype: str

rk.bulk(pd.Series(["Germany", "zzznotacountry", "France"]), to="iso3", fill_value="UNKNOWN")
# 0        DEU
# 1    UNKNOWN
# 2        FRA
# dtype: str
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
df = pd.DataFrame({"country_name": ["Tanzania", "France"]})
df["dcid"] = rk.bulk(df["country_name"], to="dcid")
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
with the other modules you need. Include `org.institutions` to look up provider codes
in the same resolver:

```python
from resolvekit import Resolver

r = Resolver.from_modules(
    module_ids=["geo.countries", "org.institutions", "org.channels"]
)
r.resolve("Médecins Sans Frontières", to="oecd:channel")             # "21029"
r.resolve("41114", from_system="oecd:channel", to="name")            # "United Nations Development Programme"
r.resolve("41114", from_system="oecd:channel", to="oecd:provider")   # "959"
```

A channel can have the same name as an institution, which makes the name
ambiguous. `prefer_types` picks the institution or the channel:

```python
r.resolve("UNDP", to="oecd:provider", prefer_types="org.institution")  # "959"
r.resolve("UNDP", to="oecd:channel", prefer_types="org.channel")       # "41114"
```

Each channel points to its parent category with a `part_of` relation:

```python
[(e.relation_type, e.target_id) for e in r.entity("org/oecd:channel:41114").relations]
# [('part_of', 'org/oecd:channel:41100'),
#  ('shares_code:oecd:provider', 'org/oecd:provider:959')]
```

The 26 channels that are also donors carry an `oecd:provider` code. Asking any
other channel for one raises `OutputMissingError`. The code belongs to
the institution, and a lookup returns that record. It returns the channel only when
the institution is not loaded. Code 918 belongs to the European Union, whose record is in
`geo.continental_unions`. Without that module, as in the resolver above, the code returns
the European Development Fund channel.

## Getting a numeric code

The ISO numeric code is the `iso_numeric` system. `"numeric"` is a short form of it:

```python
rk.resolve("Germany", to="iso_numeric")  # "276"
rk.resolve("Germany", to="numeric")      # "276"
```

The UN's M.49 list gives countries the same numbers and has more for regions. They match with `from_system="m49"` only:

```python
rk.resolve("Africa", to="m49")                        # "002"
rk.resolve("001", from_system="m49", to="name")       # "World"
rk.bulk([4, 250], from_system="m49", to="iso3")       # ["AFG", "FRA"]
```

`"021"` is the record `North America`, which has the countries of Northern America. M.49 gives `"003"` to the larger region, which `group("North America")` opens. The continent Antarctica has no M.49 number: `"010"` is the country `country/ATA`.

!!! note
    `codes_dict` contains every known code for an entity — ISO, FIPS, Wikidata,
    Data Commons, and many library-specific IDs. For Germany it currently
    carries over 40 entries. Use `rk.entity(name).codes_dict` to inspect what's
    available.

## Use one output for many calls

`rk.to()` returns an `OutputView`, which applies one output to every call. The
resolver itself does not change, so `rk.resolve()` without `to=` still returns a
result:

```python
import resolvekit as rk

iso3 = rk.to("iso3")
iso3.resolve("Spain")   # "ESP"
iso3.resolve("France")  # "FRA"

import pandas as pd
names = pd.Series(["Spain", "France", "Germany"])
iso3.bulk(names)
# 0    ESP
# 1    FRA
# 2    DEU
# dtype: str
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
list to walk a fallback chain — resolvekit returns the first value that exists:

```python
rk.resolve("France", to=["iso3", "name"])       # "FRA"  (iso3 present — first link wins)

view = rk.to(["iso3", "name"])
view.resolve("World Bank")                      # "World Bank"  (no iso3 — falls back to name)
```

Control what a view does when an entity has no value for the output, or for any
name in the chain, with `on_no_value`:

| `on_no_value` | scalar `resolve` / `snap` | `bulk` |
|---|---|---|
| `"auto"` (default) | raises `OutputMissingError` | `None` per row, counted in a `ResolvekitWarning` |
| `"raise"` | raises `OutputMissingError` | raises on first miss |
| `"null"` | returns `None` | `None` per row, no warning |

```python
# Accept entities without an ISO code: None, and not counted in the warning
iso3 = rk.to("iso3", on_no_value="null")
```

A per-call `to=` follows `"auto"`, and `bulk()` takes its own `on_no_value=`.
To get `None` for one value, use a view:

```python
rk.resolve("Kosovo", to="numeric")                       # raises OutputMissingError
rk.to("numeric", on_no_value="null").resolve("Kosovo")    # None
rk.bulk(["Kosovo", "France"], to="numeric")       # [None, "250"], with a warning
```

!!! warning "Heads up"
    `"auto"` raises for scalar `resolve()` and `snap()`, but returns `None` with
    a `ResolvekitWarning` for `bulk()`. The warning says how many matches have no
    value for the output, and names a few.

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
`ru`, `ja`, `it`, `pt`, `zh`, `ar`, `sw`. Continents and the sub-regions of UN M.49 have
names in them too, except Antarctica, which has its Italian, Japanese and Swahili names
as a country only. Chinese names match in simplified and in traditional characters.
`"name:zh"` gives the simplified one, and `"name:zh:Hant"` the traditional one of a
country, as in `rk.resolve("USA", to="name:zh:Hant")`, which gives "美國".
International organizations and groups,
such as the UN and the World Bank, have names in English, French and Spanish, as in
`rk.resolve("WHO", to="name:fr")`, which gives "Organisation mondiale de la santé".

The grammar also accepts `name:<kind>` (`canonical`, `alias`, `endonym`,
`exonym`, `acronym`) for packs that carry those name kinds; the bundled packs
currently provide canonical names, per-language names, and aliases.

The name grammar works on per-call `to=`, `EntityRecord.to()` and `rk.to()`:

```python
rk.resolve("Germany", to="name:fr")   # "Allemagne"  (per-call)

entity = rk.entity("Germany")
entity.to("name:fr")                  # "Allemagne"  (entity-level)
```

A language is two or three small letters. A locale such as `"name:fr-FR"` raises
`UnknownOutputError`, and the hint gives the token to use. A language that none of the
loaded names has, such as `"name:ko"`, raises the same error and lists the languages
that they have. In a list with another output, such as `["name:ko", "name"]`, it counts
as no value. `EntityRecord.to()` sees only one entity, so there it gives `None`.

When an entity lacks the requested language variant, `EntityRecord.to()` returns
`None`. The other calls follow [`on_no_value`](#fall-back-when-a-code-is-missing),
so `resolve()` raises `OutputMissingError`. To provide a fallback, pass a list of names to
`rk.to()`, or to `to=` on `resolve()` and `bulk()`:

```python
# French name if available, canonical English otherwise
french = rk.to(["name:fr", "name"])
french.resolve("Germany")         # "Allemagne"  (French name present)
french.resolve("Siemens AG")      # "Siemens AG"  (no French name, so it falls back)

rk.resolve("Germany", to=["name:fr", "name"])  # "Allemagne"  (per-call)
```

## Downloaded modules

The `to` outputs on this page work with all bundled modules. Downloaded modules
(admin levels of geo, cities) work the same way once you name them in
`Resolver.from_modules()`.

---

## Next

- If your input is free text rather than clean names or codes, start with [Extract entities from text](extract-entities-from-text.md) — `rk.parse()` links mentions to the same code systems shown here.
- [API reference](../reference/api.md) — full parameter listing for
  `resolve()`, `bulk()`, and `entity()`.
- [Explanation: entities and modules](../explanation/entities-and-modules.md) —
  what an entity ID is, how modules are structured, and why the code systems
  work the way they do.
