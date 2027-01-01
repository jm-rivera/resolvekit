# How to build typeahead autocomplete

Turn a partial query into a ranked list of entity suggestions with
`suggest()` — exact, prefix, infix, and typo-tolerant matches, ready to
wire into a search box.

`suggest()` is available as `rk.suggest()` at module level (added in v0.1.3)
and as `Resolver.suggest()` on any resolver instance. For scripts and notebooks,
the module-level form is the shortest path:

```python
import resolvekit as rk

for s in rk.suggest("germ", top_k=3):
    print(s.canonical_name, s.entity_id)
# Germany  country/DEU
# German Bundestag  org/oecd:agency:DEU:70
# German Postcode Lottery  org/oecd:provider:1647
```

For production services that need fine-grained control (a specific module set,
`warm=False` for lazy startup, custom `Resolver.lite()` footprint), build a
resolver and call suggest on it directly:

```python
from resolvekit import Resolver

r = Resolver.lite()   # country-level geo; or Resolver.auto() for geo + org
```

`suggest()` bypasses the resolve pipeline and the query cache by design, so
calling it on every keystroke is safe — it never raises a verdict and never
caches per-prefix state. Empty, whitespace-only, or below-floor prefixes return
`[]`.

## Quick reference table

`rk.suggest()` and `r.suggest()` accept the same parameters:

| You pass | You get back |
|---|---|
| `rk.suggest("unit")` | up to 10 `SuggestionResult`, ranked best-first |
| `rk.suggest("germny")` | typo-tolerant fuzzy matches (Germany, …) |
| `rk.suggest("united", entity_type="geo.country")` | countries only |
| `rk.suggest("united", domain="geo")` | geo packs only (simple domain name) |
| `rk.suggest("germ", to="iso3")` | each suggestion's `display` rendered as ISO-3 |
| `rk.suggest("germny", fuzzy="never")` | prefix/infix only, no fuzzy |
| `rk.suggest("")` | `[]` |

## A basic call

`suggest()` returns a `list[SuggestionResult]`, sorted best-first, capped at
`top_k` (default 10).

```python
from resolvekit import Resolver

r = Resolver.lite()
for s in r.suggest("unit", top_k=5):
    print(s.canonical_name, s.entity_id, s.match_class.value)
# United States         country/USA   exact_prefix
# United Kingdom        country/GBR   exact_prefix
# United Arab Emirates  country/ARE   exact_prefix
# Mexico                country/MEX   exact_prefix
# Venezuela             country/VEN   exact_prefix
```

Mexico and Venezuela match because one of their aliases starts with
`"unit"`. `matched_name` holds the name that the text matched, and `match_class`
says how it matched. Show both names, so that users see why an entity is in the list:

```python
for s in r.suggest("holl", top_k=2):
    shown = s.canonical_name
    if s.matched_name != s.canonical_name:
        shown += f" ({s.matched_name})"
    print(shown)
# Netherlands (Holland)
# Australia (New Holland)
```

Accents do not have to be typed: "cote" suggests Côte d'Ivoire. The same holds for
the hamza of an Arabic alef, so "ايران" suggests إيران, for ه typed in place of ة,
ي in place of ى or ئ, and و in place of ؤ. Full-width letters ("ＵＳＡ") are read as ordinary ones.

States that no longer exist come after the current places with the same
`match_class`. "ge" suggests Germany and Georgia before the German Democratic
Republic. A state comes first when its whole name is typed, as in
"yugoslavia", or when the other names have more wrong letters.

## Tolerate typos

When no name begins with the text or holds it, `suggest()` looks for the text in the other forms in which [`resolve()` reads a name](../explanation/how-resolution-works.md#candidate-generation): "N Kor" gives North Korea, "St Luc" Saint Lucia, and "The Belize" Belize. The two or three words of a name can also be in another order, as in "States United".

A text can also say more than a name, as in "Germany (DEU)", "KEN - Kenya" and "France (1)". If `resolve()` reads the name and its second part as one entity, `suggest()` offers that entity first. Only a name that holds both parts as typed comes before it: "Core resources - dev" gives "Core resources - developmental". Names that are only similar to the text, such as East Germany, are then left out.

With `fuzzy="auto"` (the default), `suggest()` runs fuzzy matching on the
bundled tiers — countries, regions, continental unions, and orgs — where the
name pool is small enough to stay fast. A misspelled prefix still surfaces the
right entity:

```python
for s in r.suggest("germny", top_k=3):
    print(s.canonical_name, s.match_class.value, s.fuzzy_score)
# Germany                      fuzzy  83.33333333333334
# German Democratic Republic   fuzzy  83.33333333333334
# Federal Republic of Germany  fuzzy  83.33333333333334
```

In a fuzzy match, the text is a misspelt name, or the misspelt start of a name or of a
word in it. One typo needs at least four letters or digits, two need eight, and three
need sixteen. Two typos in a whole name, as in "Gemrnay", need six. Two letters that
changed places are one typo. If no such name is found, the list is empty.

The name of a town can be right and missing from the loaded data. A text of one word that
is in the name of a town can have one typo, and only as a whole name. "Lagos" suggests
Laos, and "London" and "Paris" suggest nothing without the module `geo.cities`. "Brai",
the start of Brazil with a wrong letter and also a town, suggests nothing until the next
letter.

Some formal and former names, such as "Transjordan" for Jordan, match only as a whole,
also when misspelt. A name in a language that the data do not have, such as the Dutch
"Zwitserland", is found only as a misspelt name of another language. While such a name
is typed, the list can be empty until its last letters.

`fuzzy_score` is the raw RapidFuzz `partial_ratio` (0–100), set only on fuzzy
matches. It's a similarity score, not a calibrated score — don't threshold
on it the way you would on `ResolutionResult.score`.

Force or suppress fuzzy with the `fuzzy` argument:

```python
r.suggest("germny", fuzzy="never")   # prefix/infix only
# []
```

!!! info "Why"
    `"auto"` runs fuzzy only where it pays off: tiers with at most 25,000
    eligible names, excluding `geo.city` and `geo.admin2`–`geo.admin5` in the
    `geo` domain. Those types still get exact and prefix matching. The fuzzy
    pass over them would take too long for each keystroke.
    Pass `fuzzy="always"` to override the gate when you've accepted the cost.

## Filter by type or domain

Scope the candidate pool with `entity_type` (a type prefix) or `domain` (a
simple pack name). Use `entity_type` to return countries only:

```python
r = Resolver.auto()
for s in r.suggest("united", top_k=3, entity_type="geo.country"):
    print(s.canonical_name, s.entity_type)
# United States         geo.country
# United Kingdom        geo.country
# United Arab Emirates  geo.country
```

`domain` takes a simple name like `"geo"` or `"org"`. `"org"` also gives the bodies with
member countries, such as the UN and the EU. A dotted value is a type,
not a domain, so it's rejected:

```python
# ✅ simple domain name
r.suggest("united", domain="geo")

# ❌ dotted value — raises ValueError pointing you at entity_type=
r.suggest("united", domain="geo.country")
# ValueError: Domain names must be simple strings (e.g., 'geo'), not dotted...
```

## Render the display with `to=`

Each `SuggestionResult.display` is the `canonical_name`. Pass `to=`
to render it as a code or name variant instead — same grammar as
`resolve(to=...)`:

```python
for s in r.suggest("germ", top_k=2, entity_type="geo.country", to="iso3"):
    print(s.canonical_name, "->", s.display)
# Germany -> DEU
# German Democratic Republic -> DDR

for s in r.suggest("germ", top_k=2, entity_type="geo.country", to="name:fr"):
    print(s.canonical_name, "->", s.display)
# Germany -> Allemagne
# German Democratic Republic -> Allemagne de l'Est
```

When an entity has no value for the requested output, `display` is `None`.
An unknown name in `to=` raises `UnknownOutputError`, a `ValueError`, whatever
the prefix. So does a language that no loaded name has, such as `"name:ko"`, and a
browser locale such as `"name:fr-FR"`. Pass the language alone, `"name:fr"`. Former
countries and most organizations have no name in some languages, so pass a list to
show another one: `to=["name:fr", "name"]`. The list gives the first output that has a
value. A language that no loaded name has counts as no value there, so the same list
also works with your own records. It raises only if every output of the list is such a
language.

## Read match_class and ranking_quality

`match_class` tells you how the candidate was found. The values, best-first:

| `match_class` | Meaning |
|---|---|
| `exact_prefix` | the name starts with the query, or the query is the name with a code or a mark beside it |
| `token_prefix` | a word inside the name starts with the query |
| `infix` | the query appears inside a word of the name |
| `fuzzy` | a RapidFuzz near-match (typo tolerance) |

Results are sorted by a cascade — match class first, then names holding any
punctuation you typed ("G-" offers G-7 before Germany), then whole-name matches
(the query equals the name in full), then fewer typos, then more-prominent
entities where the tier carries prominence, then shorter names. So an exact
prefix always outranks a fuzzy hit, and an entity whose complete name you typed
outranks one that merely starts with the same letters.

A match on a name other than the displayed one counts with three quarters of the
entity's prominence, so "arg" offers Argentina before Algeria ("Argelia" in Spanish).
This does not apply to corrections of misspelt names.

`ranking_quality` says whether prominence helps to order the entity type. It is
`"ranked"` for the places that have prominence data: countries, regions and
subregions, continental unions, cities and administrative areas. It is
`"unranked"` for continents, organizations and your own domains. A country
without a prominence value is also `"ranked"`.

```python
# Region tiers are prominence-ranked by their member countries:
for s in r.suggest("west", top_k=3, entity_type="geo.subregion"):
    print(f"{s.canonical_name:16} {s.ranking_quality}")
# Western Asia     ranked
# Western Africa   ranked
# Western Europe   ranked
```

## Whole-name and acronym matches rank first

When the query matches an entity's complete name — common for acronyms and short
codes — that entity is lifted to the top of its match class, ahead of
more-prominent entities that merely start with the same letters. Typing an
organization's acronym surfaces it directly:

```python
r.suggest("NATO", top_k=1)[0].canonical_name
# 'North Atlantic Treaty Organization'

r.suggest("EU", top_k=1)[0].canonical_name
# 'European Union'
```

The same rule is why `suggest("niger")` returns Niger — the exact name — ahead
of the more-populous Nigeria, which only starts with those letters.

The acronym of a body of one country, such as a ministry, comes before places whose name
starts with the same letters only if `resolve()` reads it as that body. "cida" suggests the Canadian International Development Agency, and
"fin" suggests Finland before the ministries whose acronym is FIN.

## Codes

The entity whose code is the text comes before all others, by the rules of
[`resolve()`](../explanation/how-resolution-works.md#candidate-generation). An ISO code
counts in capitals, so "CHE" suggests Switzerland first and "che" suggests Czechia
("Chequia"). `matched_name` holds the code:

```python
s = r.suggest("CHE", top_k=1)[0]
print(s.canonical_name, s.matched_name)
# Switzerland CHE
```

## Set a time limit

`timeout` is a budget in seconds for one call. When it runs out, `suggest()` returns what
it has found, which can be an empty list, with a `ResolvekitWarning`. `timeout=0` returns
an empty list without one. Python shows a warning once for each line of code. A service
that counts the calls that ran out of time can turn this warning into an error, once at
startup:

```python
import warnings

from resolvekit import ResolvekitWarning

warnings.filterwarnings("error", message="suggest", category=ResolvekitWarning)

try:
    found = r.suggest("germ", timeout=0.05)
except ResolvekitWarning:
    found = None  # Count it, and leave the list on the screen as it is.
```

## Put your own entries first

A class with a `rerank()` method changes the order, for example to show the
countries that you work in, or what your users pick most, before the others. See
[Rerank candidates](rerank-candidates.md).

## Highlight the matched span

`highlight_ranges` gives the character span of the query inside `display`, ready
to bold in a UI. Offsets are Unicode **code-point** offsets, end-exclusive, into
the `display` string:

```python
for s in r.suggest("new", top_k=4, entity_type="geo.country"):
    for start, end in s.highlight_ranges:
        print(f"{s.display!r:20} match {s.display[start:end]!r} at [{start}:{end}]")
    if not s.highlight_ranges:
        print(f"{s.display!r:20} matched on the alias {s.matched_name!r}")
# 'New Zealand'        match 'New' at [0:3]
# 'Australia'          matched on the alias 'New Holland'
# 'New Caledonia'      match 'New' at [0:3]
# 'Papua New Guinea'   match 'New' at [6:9]
```

Two cases return an empty list: fuzzy matches (no reliable literal span) and
matches where the query hit an alias rather than the rendered `display`
(Australia matches "new" through an alias, but "new" isn't in "Australia").

!!! warning "Heads up"
    `highlight_ranges` uses Unicode code-point offsets, not UTF-16. JavaScript
    strings are UTF-16, so a span past a non-BMP character (an emoji, some CJK
    extensions) lands in the wrong place if you index directly. Convert
    code-point offsets to UTF-16 before slicing in the browser.

## Below-floor prefixes return an empty list

`suggest()` never raises for a bad prefix. Empty and whitespace-only inputs come
back as `[]`:

```python
r.suggest("")      # []
r.suggest("   ")   # []
```

Handle the empty list as "no suggestions yet". An empty list from a call that ran out of
[time](#set-a-time-limit) comes with a warning.

## Next

- [`Resolver.suggest()` reference](../reference/resolver.md#resolversuggest) — every parameter, the clamping rules, and the full `SuggestionResult` field list.
- [Convert between code systems](convert-between-code-systems.md) — the `to=` grammar shown here in full, including name kinds and fallback chains.
