# How resolution works

Every call to `rk.resolve()` follows the same steps: normalize the text, find the names that it can stand for, weigh what differs, and decide. This page describes each step, so that you can tell why a text gave the answer it did.

## The pipeline at a glance

```
input string
    → sentinel check      (placeholders such as "n/a" stop here)
    → normalization       (Unicode NFC, casefold, whitespace)
    → candidate generation (codes, whole names, misspelt names, starts of names)
    → filters             (as_of, country, entity_types and the rest of the context)
    → decision            (one record → resolved, several → ambiguous, none → no_match)
    → optional pivot      (to="iso3", to="flag", …)
```

Resolution makes no network calls. It reads the SQLite data that comes with the package or that you downloaded.

If you add a [capability of your own](../how-to/write-your-own-capability.md), ResolveKit combines its answers with the decision of this pipeline. The built-in methods are part of the pipeline and do not use that interface. Your code may use the network, and results then also depend on what it returns.

## Sentinel check

Before the pipeline runs, the input is tested against a blocklist of known placeholder strings: `"unknown"`, `"n/a"`, `"null"`, `"tbd"`, `"999"`, and similar. These return `no_match` immediately, unless a capability of your own that sets `overrides_stored` answers for them.

```python
import resolvekit as rk

rk.resolve("n/a").status    # no_match
rk.resolve("unknown").status  # no_match
```

The blocklist tests the whole text, with any capitals, without quotation marks around it or punctuation at the end. Entries that you add also cover a text with "the", a footnote mark at the end, or brackets and dashes around it: with `"Chad"` on the list, `"(Chad)"`, `"Chad*"` and `"The Chad"` are blocked too. A longer text that contains a blocked form still reaches the pipeline. `"<NA>"`, which pandas writes for a missing value, is on the list. `"NA"` is not, because it is also the ISO code of Namibia. The geography data reads it as a missing value, so `rk.resolve("NA")` gives no match. For Namibia, pass `from_system="iso2"`. In the candidates of `snap()`, `"NA"` is Namibia.

A record of your own with such a name is found by it. If your list of answers has a record "Other" or "None", `resolve()` and `bulk()` give that record for this text, with any capitals. Only your own records count then: the agencies of the bundled data that are called "Other" are left out. An alias such as "n/a" stays blocked, because a column of aliases can hold it for a missing value. `None` and NaN are missing values in any case, and a text that you add to the blocklist stays blocked, unless it is one of the default texts, such as "Other", which your record always answers.

You can extend or replace the blocklist:

```python
from resolvekit import Resolver, SentinelBlocklist

r = Resolver.auto(sentinel_blocklist=SentinelBlocklist(extra={"lorem"}))
```

Or disable it entirely with `sentinel_blocklist=None`.

## Normalization

Inputs that survive the sentinel check are normalized before any lookup:

1. Unicode NFC composition (so `é` and `e + combining acute` match the same entry)
2. Unicode casefolding (more thorough than `.lower()` — handles ß → ss and similar)
3. Whitespace collapse (runs of whitespace become a single space, leading/trailing stripped)

`resolve()`, `bulk()` and `snap()` also leave out what a file or keyboard put around the text: quotation marks around the whole, and characters that are not seen, such as a byte order mark. They read full-width letters and digits as ordinary ones, so `"ＫＥＮ"` is `"KEN"`. A name that is stored in that form is found as it is. `suggest()` does the same when the text as typed gives no literal match. `parse()` does not do this.

The normalized form is what gets compared against the data. The original text is preserved in `result.query_text`; the normalized form appears in `result.explain().normalized_text`.

## Candidate generation

One matcher searches the names of every loaded pack at once. It reads the text in each way that makes sense, and looks for a name that fits one of them.

**Codes.** The text is looked up in the code systems that are read without `from_system=`, such as ISO 3166 alpha-2 and alpha-3, Olympic codes, DCID, Wikidata ID, and most codes of your own records. `"DEU"`, `"DE"` and `"country/DEU"` all give Germany. A code of letters counts in capitals, so `"usa"` gives no match without the [type of the record](#abbreviations-in-small-letters). A number, such as `"840"`, matches no country. The codes that need `from_system=` are listed under [Forcing the input system](../how-to/convert-between-code-systems.md#forcing-the-input-system).

**Ways to read the text.** Besides the whole text as a name, the matcher reads it as:

| Reading | Example | Answer |
| --- | --- | --- |
| a name with its words turned around | `"Arabia, Saudi"`, `"Korea (Republic of)"` | Saudi Arabia, South Korea |
| a name and the area around it | `"Lyon, France"`, `"Kenya, Eastern Africa"` | Lyon, Kenya |
| a name and another name of the same record | `"World Bank Group (WBG)"`, `"Ceylon (now Sri Lanka)"`, `"Congo (COD)"` | the record with both names |
| a name with a mark behind it | `"Kenya (1)"`, `"Egypt*"` | Kenya, Egypt |
| a country and one of its bodies | `"Thailand Ministry of Commerce"` | the Thai ministry |
| a name with a legal form | `"Canon Ltd"` | Canon Inc. |

**Equal ways to write a word.** Case, punctuation, hyphens and function words such as "the" and "of" make no difference, and neither does the spelling of common words: "St" is "Saint", "Dept" is "Department", "N" before a name is "North", "&" is "and", "II" behind a name is "2". So `"N Korea"`, `"St Kitts"` and `"Guinea Bissau"` match stored names and count as exact. So does a name with two spaces for one, with a long dash for a hyphen, or with its accents as characters of their own (Unicode NFD). If two records differ only in such a mark, as `"Yahoo"` and `"Yahoo!"`, the one written like the text is the answer.

**Misspelt names.** When no whole name fits, the matcher looks for names whose words are a slip or two away. A slip is a letter that is missing, added, replaced or swapped with its neighbour. Words of up to four letters allow one slip, and longer ones two. `"Germny"`, `"Frnace"` and `"Untied Kingdm"` are corrected. The match has the tier `fuzzy` and `is_spelling_correction=True`. A name without its accents, such as `"Bresil"`, is found in the same way and counts as corrected.

**Starts and parts of names.** The last step takes names that have more words than the text. `"Siemens"` finds Siemens AG, `"Republic of Slovakia"` finds Slovakia, and `"New Zeal"` finds New Zealand. The tier is `fts`. Of your own records, the start of a name is enough if one record has it: `"Nairobi"` finds a record "Nairobi County Hospital". One word that only says what kind of body it is, such as `"foundation"`, stands for no longer name.

The matcher stops at the first of these steps that gives an answer. A text that is a stored name is not corrected to another. One case goes on: if the word for the form of a state stands behind the name of a country that does not have it there, a name with one wrong letter comes first. So `"Dominica Republic"` is the Dominican Republic, and counts as corrected.

### Names that match only as a whole

Formal names in other languages than English, former names such as `"British Guiana"`, and labels of statistical tables match only as a whole. `"Birma"` is Myanmar, and part of such a name finds nothing.

### Places and the areas around them

Areas are countries, regions, continents and administrative areas of the loaded modules. The record must lie in each area that the text names. When an area is known and holds no such place, the result is `no_match`: `"Houston, Ontario"` is not corrected to another name. For an organization, only a country or an area in one counts, so `"National Bank of Europe"` is not the national bank of a European country. A postal code behind the area is left out, so `"Houston TX 77002"` is Houston, Texas. A list of areas that do not contain each other, such as `"Kenya, Uganda"`, gives no match.

A context `country` or `parent_ids` chooses between places and bodies with one name, like an area in the text. A name such as `"Ministry of Finance"` that many countries use stays ambiguous if the data lacks the one of that country. So does a name of general words that the data has once: with Sri Lanka as the country, `"National Science Foundation"` is not the one of the United States.

People leave out accents, so a place that is much better known comes before one that is spelt like the text. With cities loaded, `"Sao Paulo"` is São Paulo in Brazil, and not a village stored as "Sao Paulo".

### Names in capitals

Text in capitals is read like any other. A country, region, group or organization comes before a smaller place of the same name, so `"MENA"` is the region. An acronym that the loaded data lacks can match a town: with cities and no organizations loaded, `"NASA"` gives the village of Naşa. Pass `domain="org"` or `entity_types` when a column holds one kind of name.

### Abbreviations in small letters

Most abbreviations of two or three letters, such as "EU", "G7" or "DRC", match only in capitals, because so short a text in small letters is often a word. `"eu"` gives no match and lists the European Union. Longer ones, such as `"nato"`, match in any case unless they are ordinary words. If you know that the text is a name of some type, pass the type, and capitals no longer matter:

```python
rk.resolve("drc").status                                                  # no_match
rk.resolve_id("drc", context={"entity_types": ["geo.country"]})           # country/COD
rk.resolve_id("eu", context={"entity_types": ["geo.continental_union"]})  # EuropeanUnion
```

A bundled name that matches without this comes before an abbreviation: with the type `"org"`, `"Gap"` is the company and `"GAP"` an agency. Words such as "car" and "and" are then countries too, by their abbreviation or code. `domain=` does not have this effect, and neither do types in a call of `parse()`. Abbreviations in your own data match in any case.

### Texts with another meaning

resolvekit has a list of 822 texts that are close to a stored name and mean something else. They are not corrected to that name and do not stand for part of it. `"Luanda"` is one letter from Ruanda, `"index"` from India, and `"Grækenland"`, the Danish name of Greece, two from Greenland. All three give `no_match`. The list has:

- capitals and cities of at least 100,000 people, with the names of capitals in all languages and those of cities above 1 million people in other scripts
- the larger first-level areas
- names of countries in the languages for which CLDR has moderate or modern coverage
- English words that occur in at least two sentences of Tatoeba, and French, Spanish, German, Portuguese, and Italian words that occur in at least ten
- first names and the 10,000 most common surnames of the 1990 US Census

A second list has surnames of at least 1,000 people in the 2010 US Census and companies with articles in five or more Wikipedias, if they are close to a stored word. A text of one such word needs more evidence to count as misspelt: `"Nestlé"` is not corrected to Neste, and `"Pearse"` not to Perse, the French name of Persia. Misspellings that are also such a name are lost with it.

The record that the text resembles can still be in `candidates`. An exact name or code always matches. A word that the list lacks can still be corrected, so check the results with `is_spelling_correction` in a column of free text, or pass `min_tier="exact"`.

Corrections to names in your own data stay as they are. `parse(correct_spelling=True)` uses this list and one of its own. `suggest()` does not use it, because a person picks from what it offers.

### The index of names

The matcher reads an index of all names. The package has one for its default data, and the large geographic packs come with theirs. For other data, such as your own records, resolvekit builds it when a resolver first needs it and keeps it in the [cache folder](../how-to/work-offline-and-manage-data-packs.md), under `names`. Later processes read that file. By default, a background thread opens the index while your program starts. Call [`rk.warm()`](../reference/api.md#warm) or [`Resolver.warm()`](../reference/resolver.md#resolverwarm) to wait for it, or pass `warm=False` to open it with the first query.

## Point-in-time filter (as_of)

When `context=ResolutionContext(as_of=<date>)` is passed, candidates outside their `[valid_from, valid_until)` existence window are left out. A record that is left out never influences the result.

When the text is the name or code of dropped records only, the result is `no_match` with the reason `filtered_by_constraint`. Such a text is not corrected to another name. The dropped records come first in `result.candidates`, and `explain()`, the warning of `bulk(to=)` and the review file give their dates. A valid record with the same name still matches, and `snap()` returns `None` in place of a similar candidate.

```python
from datetime import date
from resolvekit import Resolver, ResolutionContext

r = Resolver.auto()

r.resolve("South Sudan", context=ResolutionContext(as_of=date(2000, 1, 1))).status
# ResolutionStatus.NO_MATCH   (South Sudan did not exist until 2011)

r.resolve("South Sudan", context=ResolutionContext(as_of=date(2020, 1, 1))).entity_id
# 'country/SSD'
```

With no `as_of` the filter changes nothing. Coverage is curated for known-clear cases: new states (South Sudan, Montenegro, Timor-Leste) and dissolved ones (Czechoslovakia, Yugoslavia, Netherlands Antilles).

!!! note
    `within()`, `related()`, `group()`, `groups()` and `group_of()` also take `as_of`, which selects the relationships and members valid on that date.

## Weighing the differences

Each difference between the text and a name has a price: a slip, a missing word, a word of its type that is left out, words in another order. The price is set against the letters that agree. So two slips are accepted in `"Untied Kingdm"`, and one is not in `"Swed"`.

Some differences are never accepted, however much agrees:

- another number: `"Ruiru Hospital II"` is not Ruiru Hospital I
- another direction: `"Northern Cyprus"` is not Cyprus
- an area or a name in brackets that does not belong to the record: `"World Bank (Kenya)"`
- words of the name that say what it is about: `"Asian Development Fund"` is not the South Asian Development Fund, and `"Aviation"` is not the Croatian Civil Aviation Agency
- another legal form of a company: `"Siemens Ltd"` is not Siemens AG

A correction also has to be likelier than the text being a name that the data lacks. Short words and words that occur in the names of towns are therefore corrected less often.

The price gives the [score](scores.md). Prices are fitted on labelled texts.

| Match tier | Score |
|---|---|
| `exact_code` | 0.97 |
| `exact_name` | 0.95 |
| `fts` and `fuzzy` | 0.75 to 0.92 |

## Decision

One record that fits is the answer, and the status is `resolved`. When several fit equally well, these rules choose, in this order:

1. A record that you added comes before bundled records of its type. If the bundled record has another type, as when your office is called "Kenya", both are candidates. Pass `domain=` or `entity_types` to choose, or [prefer the type of your records](../how-to/rebuild-a-resolver.md#prefer-your-own-records). Two records of yours with one name are ambiguous.
2. A code comes before a name.
3. A more common kind of record comes first: a country before a region or an organization, and these before a city.
4. Among places, the one that is at least three times as well known. Otherwise all are candidates.

If more than one is left, the status is `ambiguous`, and `result.candidates` lists them. `"Congo"` is ambiguous between two countries.

**Names that need a country.** A name that bodies of several countries have, such as "Ministry of Commerce", matches a national agency only when the context or the text has its country. Without one, the result is `ambiguous` with the reason `ambiguous_without_country`, even when the loaded data has one such body:

```python
import resolvekit as rk

rk.resolve("Ministry of Commerce").status                                  # ambiguous
rk.resolve("Ministry of Commerce", context={"country": "TH"}).entity_id    # org/oecd:agency:THA:5
```

**No match.** When nothing fits, `result.candidates` has up to ten of the closest names, and `result.reasons` says what rules out the first:

| Reason | Meaning |
| --- | --- |
| `weak_spelling_correction` | The text can as well be another word or name. |
| `partial_name` | The text and the name share only some words, or the area differs. |
| `other_number`, `other_direction` | They differ in a number or a direction. |
| `filtered_by_constraint` | The text is a name of a record that the context leaves out. |
| `no_candidates` | No name is close. |

Your own records follow the same rules. Names of yours that you gave as aliases count as full names.

## Well-known places

Every place has a prominence between 0 and 1, from the number of Wikipedia and other Wikimedia pages about it, or an estimate from its population. It decides between places with the same name when one is at least three times as prominent as the next. With the city data loaded, `"Paris"` gives Paris, France, and `"Springfield"` is ambiguous. A city comes before the province of the same name around it, as in `"Udine"`. Pass `entity_types` to get the province.

!!! note
    City names need the remote geo data packs. Download each pack once, for example with `rk.download("geo.cities")`, or all of them with `rk.download_all()`. `geo.cities` is enough for cities. Those that are also administrative areas, such as Paris and Munich, are in it too.

## The explain() scorecard

`result.explain(verbosity="full")` returns a `Scorecard` you can render as text:

```python
import resolvekit as rk

result = rk.resolve("Germny")
print(result.explain(verbosity="full").as_text())
```

```
Resolution Scorecard
============================================================
Query: "Germny"
Normalized: "germny"
Status: RESOLVED
Entity: country/DEU
Score: 81.4%
Reasons: fuzzy_match
Primary Source: fuzzy
Pack: geo
Match Tier: fuzzy

Match Details:
----------------------------------------
  Sources:
    - fuzzy on name (score: 0.814)
      matched "Germany"
  Why this match:
    - Spelling corrected to "Germany"
```

If `min_tier` or a type preference changed the outcome, a "Rule Applied" line names the rule, the entities it refused or chose, and the result. The rest of the scorecard describes the decision before the rule. For a text without a match that is a stored code or short name, such as `"BiH"` or `"usa"`, the line says that it is read as one only in capitals.

Verbosity levels are `"minimal"` (the decision: status, entity ID, score, and the other lines above "Match Details"), `"standard"` (adds sources, evidence, and alternatives), and `"full"` (adds trace events and timing).

## Why results are deterministic

The same text gives the same result as long as the data and the package version stay the same:

- **Fixed data.** Resolution reads files that change only when you update the package or download a data release.
- **No language model.** Names are compared by lookup and by counting letters.
- **No chance.** No step draws random numbers, and every order is fixed.

The data version is available at `rk.default().info.data_version`.

If the names of one pack cannot be read, such as from a damaged disk, a code or whole name in another pack still matches. Any other text has the status `error`, because that pack could hold a better match.

## parse() and the same pipeline

`rk.parse()` finds the names in free text, and then decides each with the same rules. It returns a score and character offsets for each match. See [Extract entities from text](../how-to/extract-entities-from-text.md) for usage.

## Next

[Scores](scores.md) explains how to read the score and how to handle the `ambiguous` case in pipelines that need a single answer.

[Entities and modules](entities-and-modules.md) describes what an `EntityRecord` contains and how bundled and remote modules differ.
