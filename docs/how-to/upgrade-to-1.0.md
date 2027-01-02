# How to upgrade to 1.0

This guide lists what to change in code and files written for 0.1. It compares 1.0 with 0.1.13, the last release before it. An older 0.1 can have other scores and other members in its groups. Find your section by how you use ResolveKit:

- [You resolve names](#you-resolve-names) with `resolve()`, `bulk()`, `parse()` or `snap()`.
- [You load your own data](#you-load-your-own-data) with `from_records()` or `augment()`.
- [You review columns](#you-review-columns) with `to_review()` and a crosswalk.
- [You store results or IDs](#you-store-results-or-ids).
- [You wrote your own matching](#you-wrote-your-own-matching) or data packs.

The first two sections start with the changes that give a different answer without an error. Most removed names and arguments raise an error that says what to use. The [changelog](https://github.com/jm-rivera/resolvekit/blob/main/CHANGELOG.md) has every change.

## Before you upgrade

Save the answers of 0.1 for a sample of your own names, so that you can compare them:

```python
import json

import resolvekit as rk

names = ["Germny", "UNICEF", "Total", "76"]  # Use a sample of your own names.
with open("before.json", "w") as file:
    json.dump({name: rk.resolve(name).entity_id for name in names}, file)
```

Upgrade, then list the names whose answer changed. An ID that 1.0 replaced with another ID for the same entity is not a change:

```python
import json

import resolvekit as rk

with open("before.json") as file:
    before = json.load(file)
for name, old in before.items():
    if old and (entity := rk.entity(old)):
        old = entity.entity_id  # The ID that replaces an old one.
    if (new := rk.resolve(name).entity_id) != old:
        print(f"{name}: {old} -> {new}")
```

## You resolve names

### Answers that change without an error

| Input | 0.1 | 1.0 |
| --- | --- | --- |
| Part of an organization or group name, such as "Aviation" or "Developing countries" | An organization or group that has the word in its name | No match, with the names that contain the text in `candidates` |
| Part of a country name, such as "Santa", "Sierra" or "Russian" | A country that has the word in one of its names | No match, with the countries in `candidates`. Common short forms, such as "Czech" and "Burkina", still match |
| Part of the name of a region or town, such as "Phnom" or "Pasture" | A place that has the word in its name | No match, with the places in `candidates`. The kind of place can still be left out, as in "Chernihiv" for Chernihiv Oblast |
| A misspelt name that could be another name or an ordinary word, such as "Swed" or "Male" | A country | No match, with the likely names in `candidates`. A misspelling that leaves one likely name, such as "Preu" for Peru, still matches |
| A misspelt name that several entities have, or that is part of the name of another one, such as "Ministry of Economy and Finanse" | Often one of them | Ambiguous when the correct name is |
| The name of a ministry or office that many countries have, such as "Ministry of Commerce" | The agency of the one country in the data, here Thailand | Ambiguous. Pass the country, as in `context={"country": "TH"}` |
| The name of a party that many countries have, such as "Republican Party" | The party of the United States | Ambiguous. Pass `context={"country": "US"}` for that one |
| A misspelt acronym of up to five characters, such as "NATOO" for NATO or "OPECC" for OPEC, also in `snap()` | The body or group | No match, usually with the body in `candidates`. A longer acronym, such as "COMESSA" for COMESA, still matches |
| `on_ambiguous="best"` with a country in the context, for an agency or party that only other countries have in the data | The agency of another country | `None`, and `bulk()` counts the row in its warning |
| "<NA>", which pandas writes for a missing value | Namibia, in a resolver with only the `geo` domain | No match |
| A number, such as 840 or "76" | A country | No match. Pass the system of your column, such as `from_system="iso_numeric"` |
| A code of radio, railways or barcodes, such as "ARS" or "RC" | A country | No match, unless it is also an ISO or Olympic code. Pass the system, such as `from_system="itulettercode"` |
| "ANT" | The Netherlands Antilles | Ambiguous with Antigua and Barbuda, whose Olympic code it is. Pass `from_system="iso3"` or `"ioccountrycode"` |
| "ROC" | Taiwan | No match, with Taiwan in `candidates`. It was also the code of the Russian team at two Olympic Games. "R.O.C." and "Taiwan (ROC)" still match |
| The acronym of a ministry or office that many countries have, such as "MAG" or "DOE", and "EPA" with another country than the United States in the context | The agency of the one country in the data | Ambiguous. Pass the country of the agency |
| `to="iso2"` for a city or province, such as London | "GB-LND" | `OutputMissingError`, and `None` in `bulk()`. Use `to="iso3166_2"` |
| `from_system="iso2"` with the code of a province, such as "CA-BC" | British Columbia | No match. Use `from_system="iso3166_2"` |
| A FIPS 10-4 code that is no ISO code, such as "SW" or "WA" | The country, here Sweden or Namibia | No match. Pass `from_system="fips104"` |
| An organization, such as "UNICEF" or "GAVI" | One of several records for it, or an ambiguous result | Its only record, often with another ID |
| "UNICEF" or "World Bank", in a resolver with only the `geo` domain, such as `Resolver.auto(domains=["geo"])` | A record of the UN statistics, or the list of low-income countries | No match. These organizations are in the modules of the `org` domain. Those with member countries, such as the UN and NATO, still match. Open the resolver with both domains |
| "EU Institutions" or "European Commission" | `DAC/EUInstitutions` or an agency | `EuropeanUnion`, which has the donor code 918 |
| `domain="org"`, or `entity_type="org"` in `suggest()`, with "NATO", "UN" or another body with member countries | `ValueError` from `resolve()` of the default resolver. With `routing_mode="explicit"` or in `suggest()`, other organizations or no match | The body, such as `groups/NATO`. Its ID has not changed. A resolver opened with `domains=["org"]` does not load these bodies: name `geo.continental_unions` and `geo.regions` in `from_modules()` |
| `entity_types=["geo.organization"]` in `context=`, with a list of countries such as "Least Developed Countries", "Africa (DAC)" or a World Bank income group | The list, such as `groups/UN.LDC` | No match. Lists have the type `geo.region`, which also accepts bodies such as ECOWAS and the UN |
| The `entity_type` of ECOWAS, CARICOM and 34 other bodies in published statistics | `geo.region` | `geo.organization`. `suggest()` with `entity_type="geo.region"` leaves them out |
| "NATO" with `domain="org"`, when you load your own organizations with that domain beside the bundled `geo` data | Your record called NATO, or no match | `groups/NATO`, also if one of your records has the name. To search your records alone, load them with a domain of their own, such as `domain="suppliers"`, and pass that |
| "MSF", "ICE", "WEF" and 43 other codes of accounts and units | A fund of the Inter-American Development Bank, or a unit | No match, or ambiguous. The full names match |
| An OECD donor code, such as "1012" | The donor | No match, or a country with the same code. Pass `from_system="oecd:provider"` |
| A company with another legal form of the same language, such as "Canon Ltd" for Canon Inc. | No match | Usually the company |
| A company with a legal form of another language, such as "Siemens Ltd" for Siemens AG | No match | No match, with the company as a candidate |
| A misspelt name | `match_tier` is `exact_name` or `fts` | `match_tier` is `fuzzy`, and the score is usually lower |
| A text with another number or direction than the closest record, such as "Ward 4 Clinic" for "Ward 3 Clinic" or "East Virginia" for "West Virginia", also in `snap()` | The record | No match, with the record in `candidates` |
| `to="name"` for seven countries, such as "Macedonia [FYROM]", "Congo [DRC]" and "Turkey" | That name | "North Macedonia", "Democratic Republic of the Congo", "Republic of the Congo", "Türkiye", "Czechia", "Cabo Verde" and "Timor-Leste". The old names still match. To join with files that hold them, use a code such as `to="iso3"` |
| `context={"country": "RU"}` with "Russia" | No match | `country/RUS` |
| `resolver.within("EU", entity_type="geo.country")` | An empty list | The 27 member states |
| `resolver.within("Europe", entity_type="geo.country")` | 59 places, with former countries and overseas territories | 52 places that exist today. Pass `as_of=` for a past date |
| `resolver.related("Kenya", relation="member_of")` | The groups that Kenya belongs to | An empty list with a warning, and `entity("Kenya").relations` has no groups. Use `resolver.groups(member="Kenya")` |
| `snap(query="Congo", candidates=["Congo-Brazzaville", "Congo-Kinshasa"])` | One of them | `None`, because the query names both |
| `snap(query="Tanzanya", candidates=["Tanzania", "Kenya"])` | `"country/TZA"` | `"Tanzania"`, as in your list. For the ID, pass `to=EntityRecord` and read `entity_id`. A candidate given as an ID still returns that ID, also when it is an old one |
| `snap()` with a text that names no candidate, such as "united" with `["country/USA"]` | The closest candidate | `None`. For the closest one, pass `max_distance=0.6` |
| `snap(query="Congo", candidates=["Congo", "DR Congo"])` | "DR Congo" | `"Congo"`, because the query equals it |
| `snap(query="Other", candidates=["Germany", "Other"])` | `None` | `"Other"`. With `to=` the answer is still `None`, because "Other" names no entity |
| `parse()` on ordinary words such as "peace" | An organization | No link. Such a name links only in its stored capitals |
| `parse()` on a word of another language that is also the name of a country, such as German "Mann" or Russian "того" | The country, here the Isle of Man or Togo | No link. Most of these names link with a capital, as in "Того" |
| `parse()` on an acronym that mostly means another body, such as "EDF" or "RCN" | A fund or agency | No link. The full names link, and `resolve()` reads the acronyms |
| `parse()` on a code of two letters in a sentence, such as "IT" in "our IT team" | The country | No link, except for "US" and "UK". It still links [beside the name of the country, in a list, or alone](extract-entities-from-text.md#codes) |
| `parse()` on a name that agencies of several countries share, such as "police" or "Ministry of Health" | An ambiguous mention or an agency | No link, unless `context=` leads to one of them, such as `{"country": "BR"}` |

Every loaded domain is now searched, so a resolver with places and organizations can find a name that it missed before. Pass `domain="geo"` or `domain="org"` to search one domain. Bodies with member countries, such as the UN and the EU, are found with either.

`within()` and `parent_ids` in `context=` now read the published lists of each group, so regions such as "Africa" and "Western Europe" have other members.

A group list whose source does not allow every use now gives a `GroupTermsWarning`, for example `group("SIDS")` or `resolver.within("Small Island Developing States")`. Python run with `-W error` turns it into an error. To silence it, use `warnings.simplefilter("ignore", rk.GroupTermsWarning)`. [`GroupTermsWarning`](../reference/api.md#grouptermswarning) lists the calls that give it. For the small island developing States, `group("SIDS", source="UN-OHRLLS")` is an open list with [a few other members](resolve-group-membership.md#when-the-publisher-you-need-is-restricted).

`Resolver.auto()` and the default resolver load only the data that ships with an installed package. They no longer load modules that you downloaded, and 1.0 does not read data that 0.1 downloaded. Download the modules again, and name every module that you use:

```python
import resolvekit as rk
from resolvekit import Resolver

rk.download("geo.cities")
resolver = Resolver.from_modules(module_ids=["geo.countries", "geo.cities"])
```

`bulk(to=...)` still gives a missing value for a row without a value, and now also warns once. The warning counts those rows and lists the spelling corrections and the texts read as codes. To accept a cause without the warning, set its policy to `"null"`, for example `on_no_match="null"`.

In pandas, the columns of text from `bulk(to=...)`, `BulkResult.to()`, `add_columns()`, `unnest()` and `group_of()` have the dtype `str`, or `string` before pandas 3. They had the dtype `object`. A missing value is now NaN or `pandas.NA`, where it was `None`. Replace `value is None` with `pd.isna(value)`. Replace `if code:` with `if pd.notna(code):`, because `if code:` is true for NaN and raises `TypeError` for `pandas.NA`. For the old column, use `column.astype(object).where(column.notna(), None)`.

`resolve(to=...)`, `resolve_id()`, `require_id()` and `snap()` still give the same values, and now warn when the text was read by correcting its spelling, such as "Germny" for Germany.

`BulkResult.unnest()` keeps the index of a pandas Series. It used to number the rows from 0. It also has a column `match_reason` at the end. Its column `confidence` is now `score`, and so is that of `ParseResult.to_dataframe()`.

`BulkResult.summary()` has three more fields at the end: `blank`, `ignored` and `corrected`. Rows without text, and texts that `Corrections` ignores, are no longer in `no_match`, and `failures` leaves them out. Code that unpacks five values, or that reads blank rows from `failures`, needs a change. `ParseResult.summary()` has the same fields.

### Group names and members

`groups()` uses new names for 32 of the 55 names that `known_groups()` returned:

| 0.1 name | 1.0 name |
| --- | --- |
| `"Africa (DAC)"`, `"America (DAC)"`, `"Asia (DAC)"`, `"Caribbean (DAC)"`, `"Central America (DAC)"`, `"Eastern Africa (DAC)"`, `"Europe (DAC)"`, `"Far East Asia (DAC)"`, `"Melanesia (DAC)"`, `"Micronesia (DAC)"`, `"Middle Africa (DAC)"`, `"Middle East (DAC)"`, `"Northern America (DAC)"`, `"Oceania (DAC)"`, `"Polynesia (DAC)"`, `"South America (DAC)"`, `"Southern Africa (DAC)"`, `"Western Africa (DAC)"` | The same name without `" (DAC)"` |
| `"Caribbean and Central America (DAC)"` | `"Central America and the Caribbean"` |
| `"North of Sahara (DAC)"` | `"Northern Africa"` |
| `"South and Central Asia (DAC)"` | `"Southern and Central Asia"` |
| `"South of Sahara (DAC)"` | `"Sub-Saharan Africa"` |
| `"Eurozone"` | `"Euro area"` |
| `"Landlocked Developing Countries"` | `"Landlocked developing countries"` |
| `"Least Developed Countries"` | `"Least developed countries"` |
| `"Small Island Developing States"` | `"Small island developing States"` |
| `"OECD Development Assistance Committee"` | `"DAC Members"` |
| `"OECD Non-DAC Countries"` | `"Non-DAC countries"` |
| `"World Bank High-Income Countries"` | `"High income"` |
| `"World Bank Low-Income Countries"` | `"Low income"` |
| `"World Bank Lower-Middle-Income Countries"` | `"Lower middle income"` |
| `"World Bank Upper-Middle-Income Countries"` | `"Upper middle income"` |

`group()` accepts all 55 old names, so test a name with `group()` and not against the list of `groups()`. Several publishers use the new names of the DAC regions, and `group()` with such a name can return another list. `group("Europe (DAC)")` has 15 countries and `group("Europe")` has 51. `group("Middle East")` raises `AmbiguousGroupError`. To keep the DAC list under its new name, pass `source="OECD"`, as in `group("Europe", source="OECD")`.

These lists have other members:

| Group, by its 0.1 name | 0.1 | 1.0 | Change |
| --- | --- | --- | --- |
| `"OECD Development Assistance Committee"` | 32 | 33 | Adds Romania. It is an Associate since 19 December 2025, and the OECD's code list counts it under the DAC |
| `"Least Developed Countries"` | 44 | 43 | Removes Laos |
| `"Small Island Developing States"` | 37 | 53 | Adds 16, such as Aruba and Puerto Rico |
| `"BRICS"` | 10 | 11 | Adds Saudi Arabia. The BRICS presidency lists it, and it has not formally accepted |
| `"World Bank High-Income Countries"` | 82 | 86 | Adds American Samoa, the Faroe Islands, Greenland and Guam |

### Code to change

| 0.1 | 1.0 |
| --- | --- |
| `result.confidence` | `result.score`. It is not a probability |
| `Resolver.auto(confidence_threshold=...)` | There is no score threshold for `resolve()` or `bulk()`. To apply one, keep an answer when `result.entity_id` is set and `result.score` is at least your threshold. The score of a `no_match` result is `None`. `min_tier=` on a call limits the [kinds of match](../reference/api.md#resolve), and takes no number |
| `parse(text, confidence_threshold=0.8)` | `parse(text, min_score=0.8)` |
| `rk.configure(default_to="iso3")`, `Resolver.auto(default_to="iso3")` | `rk.to("iso3")`, `Resolver.auto().to("iso3")` |
| `resolve(text, as_result=True)` | `resolve(text)` |
| `on_missing=` | `on_no_value=` |
| `bulk(not_found="null")` | `bulk(on_no_match="null")` |
| `bulk(not_found="UNKNOWN")` | `bulk(fill_value="UNKNOWN")`, which also fills ambiguous rows |
| `df["country"].resolvekit.bulk(...)` | `df["country"].resolvekit.resolve(...)`, with the same arguments |
| `bulk(output="frame")` or `"record"` | `result = bulk(...)`, then `result.unnest()` for the columns and `result.to("iso3")` for the values |
| `Resolver.auto(routing_mode=...)` | Leave it out. Every loaded domain is searched, and `domain=` limits a call |
| `context={"languages": [...]}` | Leave it out. Names in every language are searched |
| `suggest(text, context=...)` | `domain=` or `entity_type=`. `context=` takes only `hints` |
| `resolver.members_of("EU")` | `resolver.group("EU").countries()` |
| `resolver.members_of("EU", as_of=day, as_codes="iso3")` | `resolver.group("EU", as_of=day).countries(to="iso3")` |
| `resolver.is_member("France", "EU")` | `resolver.group("EU").contains("France")` |
| `resolver.known_groups()` | `sorted({group.name for group in resolver.groups()})`. Many [names differ](#group-names-and-members) |
| `for name in resolver.known_groups(): resolver.members_of(name)` | `for group in resolver.groups(): group.countries()`. Several publishers use one name, so `group(name)` can give another list, or raise `AmbiguousGroupError` |
| `resolver.resolve_explained(text)` | `result = resolver.resolve(text)`, then `result.explain()` |
| `resolver.resolve_detailed(text)` | `resolver.resolve(text)`, with the candidates in `result.candidates` and their evidence in `result.explain()` |
| `generation_ms`, `features_ms`, `scoring_ms`, `constraints_ms` and `decision_ms` in `scorecard.timing` | Leave them out. They did not measure those steps |
| `resolver.available_packs` | `resolver.domains`, a sorted list |
| `resolver.data_version_summary()` | `resolver.info.data_version`, which is `None` without loaded modules |
| `entity(iso3="FRA")`, `entity(wikidata="Q142")` | `entity("FRA", from_system="iso3")`, `entity("Q142", from_system="wikidata")` |
| `entity(alpha_2=...)`, `entity(alpha_3=...)`, `entity(numeric=...)` | `from_system="iso2"`, `"iso3"` or `"iso_numeric"` |
| `entity.attribute("prominence")` | `entity.prominence` |
| `entity.attribute()` with `"source"`, `"source_class_family"` or `"raw_entity_type"` | Leave it out. The data no longer has these attributes, so it gives `None` |
| The modules `org.providers` and `org.lenders` | `org.institutions` |
| The types `org.development_finance_provider` and `org.lending_entity` in `context=` or `entity_type=` | `org.institution` |
| `Resolver.from_modules(domains=...)` | `module_ids=` with only the modules that you want |
| `Resolver.from_datapacks(domains=...)` | Pass only the paths of the packs that you want |
| `RefinementHint` and `RoutingMode` in `resolvekit.types` | Leave them out. No result or argument uses them |
| `resolvekit.diagnostics` | `resolver.diagnostics` |
| `from resolvekit.core.model import SuggestionResult`, or any other import from `resolvekit.core` | `from resolvekit.types import SuggestionResult`. Errors are in `resolvekit.errors` |

### Calls that now raise

- An unknown name in `to=` raises `UnknownOutputError` before any lookup. It used to raise `UnknownCodeSystemError`, and only when something matched. Both are `ValueError`. A language that no loaded name has, as in `to="name:ko"`, raises it too, unless a list such as `["name:ko", "name"]` has another output. `suggest()` and `bulk()` used to give `None` for each row.
- `resolve(to=...)` and `snap(to=...)` raise `OutputMissingError` when the entity has no value for the output. For `None`, use `rk.to("numeric", on_no_value="null").resolve(...)`.
- `resolve(to=...)` raises `ResolutionError` when the lookup fails or runs out of time. It used to return `None`.
- `bulk(context={"country": ["FR", "DE"]})` raises `ValueError`. A list is one value for every row, so in 0.1 nothing matched. Pass a pandas or polars `Series` to give each row its own country. In 0.1 that matched nothing either.
- A context key that the searched data cannot apply raises `UnknownContextKeyError`. An unknown type or parent gives a warning.
- `suggest(entity_type=[])` and `within(..., entity_type=[])` raise `ValueError`. They used to give an empty list. Leave the argument out to get every type. A type that nothing loaded has still gives an empty list, now with a warning.
- An empty list in `domain=` raises `ValueError` in every call. In `resolve()`, `resolve_id()`, `bulk()`, `entity()` and `snap()` it used to mean every domain, and in `suggest()`, `parse()` and lookups with `from_system=` none. Leave the argument out to search every domain.
- `suggest(domain=...)` raises `UnknownDomainError` for a domain that is not loaded, and `suggest(fuzzy=...)` raises `ValueError` for an unknown value. Load the module, or correct the name.
- `resolve(None).reasons` has `invalid_query`, as for an empty text. It used to have `invalid_input_type`.
- `parse_bulk()` raises `TypeError` for a cell that is neither text nor a number, such as a date, `True` or a list. It used to scan the printed form of the value. Missing values still have no mentions.
- `rk.download()` raises `DownloadError` in place of the errors of `requests`.
- `RESOLVEKIT_OFFLINE` and `RESOLVEKIT_AUTO_DOWNLOAD` raise `EnvironmentVariableError` for a value that is not a yes or a no. `RESOLVEKIT_OFFLINE=True` used to be ignored.

`except ResolverError` catches every error class in `resolvekit.errors`. Wrong arguments still raise `ValueError` or `TypeError`. `ResolvekitWarning` is the class of every warning.

## You load your own data

### Answers from your data that change without an error

- An attribute column called `flag` or `numeric` in your data is what `to=` returns. It used to return the built-in value or `None`.
- `attributes` in `context=` filters your own records. It used to be ignored.
- A new entity from `augment()` gets another ID. With an ID column it is `my_data/<your ID>`, and without one `my_data/<hash>-0`. Both used to be `my_data/0`. Name an ID column if you store the IDs.
- An ID that a dataframe holds as a float, such as `250.0`, gives `custom/250`. It used to give `custom/250.0`. Update the IDs that you saved. Names, aliases and types lose the ".0" too.
- `suggest()` prefers places whose displayed name matches, so the order changes for some short texts: "arg" gives Argentina before Algeria ("Argelia"), and "de" gives Denmark before Germany ("Deutschland"). States that no longer exist come after the current places of the same `match_class`.
- `suggest()` gives fewer fuzzy matches, and can give an empty list, because it leaves out names that do not resemble the text. "germny" gives Germany and no longer Greece.
- `suggest()` corrects misspelt names of your own cities and of `geo.admin2` to `geo.admin5`, unless you load them with `domain="geo"`. These names count towards the limit of 25,000 names, above which `fuzzy="auto"` corrects none.
- `from_records(domain="org")` and `augment()` now correct misspelt names. "Horizonn Logistics" finds your record called Horizon Logistics, with `is_spelling_correction=True`. Pass `min_tier="exact"` to refuse corrections.
- `errors` in the report of `augment()` has a message for each skipped and ambiguous row. It was always empty.
- `augment()` warns when it leaves out a row that `on_miss` does not ask to leave out, such as an ambiguous one.
- `augment()` does not link a row by a code that an earlier `augment()` replaced. With `on_miss="mint"` the row becomes a new entity, with a warning. Add a second key, such as `link_on=["code", "name"]`, to link late rows with an old code.
- `augment()` warns when two entities get or have the same code.

### Data to change

- A blank `entity_type` in `from_records()` raises `ValueError`. An empty string used to give the domain as the type. Leave the argument out for that.
- Rows of `augment()` that link to one entity and differ in a code or an attribute raise `RecordsError`. One of the values used to be kept. For a table with one row for each country and year, keep one year or give each year its own column.
- With `link_on=["code", "name"]` in `augment()`, a row with a code that no entity has does not link by name to an entity with another code. Use `link_on=["name"]` to link such rows.
- Two records with the same ID raise `RecordsError`. Put the aliases of one entity in a list, in one record.
- A list, a dict, bytes or an infinite number in an ID, name, code or type column raises `RecordsError`. So does a dict, bytes or an infinite number in an alias column. Convert the value to text, or leave the column out.
- A CSV row with more filled cells than the header raises `RecordsError`. Put quotation marks around a value that holds the separator.
- A CSV file with a quotation mark that is out of place or never closed raises `ValueError`, and so does one with two columns of the same name. Write a quotation mark inside a value twice, and rename the column.
- A JSON or JSONL file with an object that has a key twice raises `ValueError`. Only the last value of the key was read. Give each record its own ID, and each field its own name.
- Spaces around an ID are left out, so `"F1"` and `"F1 "` are the same ID.
- A column named in `id`, `aliases`, `attrs`, `add_attrs` or `add_aliases` must be in the data.
- A code or attribute cannot have the name of a built-in output, such as `name` or `aliases`, and a code cannot be called `numeric`. Rename it, for example with `codes={"my_name": "name"}`. An attribute also cannot have the name of a code that is read from another column.

`RecordsError` lists every record that cannot be used, so one run shows all of them.

## You review columns

`Corrections` replaces `Crosswalk`. It holds only the answers that a person gave, and reads the review file itself, so there is no second file. A resolver opened with it follows the answers in `resolve()`, `bulk()`, `parse()`, `entity()` and `group_of()`. `snap()` and `suggest()` do not use them:

```python
import resolvekit as rk
from resolvekit import Resolver
from resolvekit.capabilities import Corrections

rk.bulk(["Congo", "France"]).to_review("review.csv")
# Fill in the chosen column.
resolver = Resolver.auto(capabilities=[Corrections.from_csv("review.csv")])
resolver.bulk(["Congo", "France"], to="iso3")
```

| 0.1 | 1.0 |
| --- | --- |
| `result.to_crosswalk(review="review.csv")` | `Corrections.from_csv("review.csv")` |
| `Crosswalk.from_csv(path)` | `Corrections.from_csv(path)`, which also reads the files of `Crosswalk.to_csv()`. Read the warning below first |
| `Crosswalk.from_dict({"X": rk.IGNORE})` | `Corrections({"X": Reject()})` |
| `bulk(values, crosswalk=crosswalk)` | `Resolver.auto(capabilities=[corrections]).bulk(values)` |
| `CrosswalkError`, from `bulk()` | `CorrectionsError`, when the resolver opens |

!!! warning "Load the review file, not the crosswalk file"
    A file of `Crosswalk.to_csv()` holds the automatic matches of 0.1 as well as the answers of a person, and does not say which is which. `Corrections` treats every row as the answer of a person, so a wrong match of 0.1, such as "Santa" as Vatican City or "Narnia" as Denmark, comes back and wins over the matching of 1.0. Load the review file that you filled in. If you only have the crosswalk file, delete the rows that nobody checked before you load it.

A crosswalk also held the exact matches of the first run, so a later data release did not change them. A review file does not hold them. To keep an answer fixed, write it in the file. `Corrections` does not distinguish capitals, so an answer for "congo" also applies to "Congo", unless that text has its own.

To use the corrections in `rk.bulk()`, open a block with `rk.override(resolver)`. The pandas and Polars accessors also take `resolver=`. The answers also change `parse()`, so read prose with a resolver that has none.

`to_review()` now also lists spelling corrections and other matches that are not exact, and keeps the rows that a person filled in. [How to reconcile a column](reconcile-a-column-with-review.md) has all the steps.

## You store results or IDs

- Entity IDs: no country ID has changed. 377 IDs of organizations, groups and UN statistics regions have a replacement, which `rk.entity(old_id).entity_id` gives. Store the new ones, because `resolve()` does not read every old one.
- `politicalParty/None`, `politicalParty/Other` and `politicalParty/Unknown` are gone, and have no replacement. They stood for a missing value. `undata-geo/G00003070`, which the data of early 0.1 releases had for "Taiwan province of China", has none either. Use `country/TWN`. A review file that names one raises `CorrectionsError`.
- Stored results: rename `confidence` to `score`. A result ignores fields that it does not have, so the old name is lost without an error. Scores are on another scale, so do not compare stored ones with new ones. The `match_tier` value `"acronym"` no longer appears: an acronym is `"exact_name"`. The keys `trace` and `refinement_hints` are gone from `to_dict()` and `to_json()`.
- Pickled results: 1.0 does not open a pickle that 0.1 wrote. Store a `ResolutionResult` with its `to_dict()` or `to_json()`.
- Saved evaluation datasets: a suggest case with an empty, blank or renamed `entity_type` no longer loads. Remove the field from the file, or use the new name, such as `org.institution` for `org.lending_entity`. A case with an empty list or a dotted name in `domain` does not load either.
- Review files of 0.1 still work, in `to_review()` and in `Corrections.from_csv()`. New files have `cand_1_score` in place of `cand_1_conf`, and start with a byte order mark. Read them in Python with `encoding="utf-8-sig"`.

## You wrote your own matching

[`Capability`](write-your-own-capability.md) is the supported way to add your own matching. Write `match()` for answers that are certain, `search()` for scored candidates, and `rerank()` to put candidates in order.

`resolvekit.extensions`, `resolvekit.core`, `resolvekit.packs` and `resolvekit.shared` are gone, and an import from them raises an `ImportError`. Results, records, `TraceSink`, `TextNormalizer` and `NormalizationProfile` are in `resolvekit.types`. `EntityStore` and `register_pack_factory()` are now [private](../reference/stability.md#private). They are in `resolvekit._core` and `resolvekit._packs`, and can change in any release.

The pipeline of sources, constraints, scorers and decision policies is gone. Its classes, such as `CandidateSource`, `Scorer`, `DecisionPolicy`, `FeatureVector` and `PipelineConfig`, have no replacement of the same form. One matcher now reads the names of every domain. Write a `Capability` for what your source, scorer or constraint did.

If you keep using the private names:

- An `EntityStore` implements `code_systems()` and `attribute_names()`.
- `Resolver` no longer has `store_for()`, `store_for_domain()` or `pack_normalizers`. Read the data with `entity()`, `names()`, `related()` and `within()`. `resolve_explained()`, `resolve_detailed()`, `available_packs` and `data_version_summary()` are gone too, with the replacements [above](#code-to-change). A subclass that overrides one of these gets no error, and its method is not called.

The changelog lists the changes to `resolvekit.builder` and `resolvekit.calibration`.

## See also

- [Reconcile a column with a review](reconcile-a-column-with-review.md)
- [Work with country groups](resolve-group-membership.md)
- [Errors and their codes](../reference/api.md#errors)
