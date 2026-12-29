# How to upgrade to 1.0

This guide lists what to change in code and files written for 0.1. Find your section by how you use ResolveKit:

- [You resolve names](#you-resolve-names) with `resolve()`, `bulk()`, `parse()` or `snap()`.
- [You load your own data](#you-load-your-own-data) with `from_records()` or `augment()`.
- [You review columns](#you-review-columns) with `to_review()` and a crosswalk.
- [You store results, recipes or bundles](#you-store-results-recipes-or-bundles).
- [You wrote your own matching](#you-wrote-your-own-matching) or data packs.

Each section starts with the changes that give a different answer without an error. A removed name or argument raises an error that says what to use. The [changelog](https://github.com/jm-rivera/resolvekit/blob/main/CHANGELOG.md) has every change.

## Before you upgrade

Save the answers of 0.1 for a sample of your own names, so that you can compare them:

```python
import json

import resolvekit as rk

names = ["Germny", "UNICEF", "Total", "76"]  # Use a sample of your own names.
with open("before.json", "w") as file:
    json.dump({name: rk.resolve(name).entity_id for name in names}, file)
```

Upgrade, then list the names whose answer changed:

```python
import json

import resolvekit as rk

with open("before.json") as file:
    before = json.load(file)
for name, old in before.items():
    if (new := rk.resolve(name).entity_id) != old:
        print(f"{name}: {old} -> {new}")
```

## You resolve names

### Answers that change without an error

| Input | 0.1 | 1.0 |
| --- | --- | --- |
| Part of an organization or group name, such as "Aviation" or "Developing countries" | An organization or group that has the word in its name | No match, with the names that contain the text in `candidates` |
| A short misspelt name, such as "Preu" | A country | No match. One wrong letter needs five letters, and two need nine |
| A code that several places own, such as "76" | One of them | Ambiguous. Pass `from_system="iso_numeric"` |
| An organization, such as "UNICEF" or "GAVI" | One of several records for it | Its only record, often with another ID. Old IDs still work as input |
| An OECD donor code, such as "1012" | The donor | No match. Pass `from_system="oecd:provider"` |
| A company with another legal form, such as "Danone Ltd" | No match | The company |
| A misspelt name | `match_tier` is `exact_name` or `fts` | `match_tier` is `fuzzy`, and the score is lower |
| `context={"country": "RU"}` with "Russia" | No match | `country/RUS` |
| `resolver.within("EU", entity_type="geo.country")` | An empty list | The 27 member states |
| `resolver.within("Europe", entity_type="geo.country")` | 59 places, with territories | 52 countries that exist today. Pass `as_of=` for a past date |
| `snap(query="Congo", candidates=["Congo-Brazzaville", "Congo-Kinshasa"])` | One of them | `None`, because the query names both |
| `parse()` on ordinary words such as "peace" | An organization | No link. Such a name links only in its stored capitals |

Every loaded domain is now searched, so a resolver with places and organizations can find a name that it missed before. Pass `domain="geo"` or `domain="org"` to search one domain.

`Resolver.auto()` and the default resolver load only the data that ships with an installed package. They no longer load modules that you downloaded. Name those:

```python
from resolvekit import Resolver

resolver = Resolver.from_modules(module_ids=["geo.countries", "geo.cities"])
```

`bulk(to=...)` still gives `None` for a row without a value, and now also warns once with the number of such rows. To accept a cause without the warning, set its policy to `"null"`, for example `on_no_match="null"`.

### Code to change

| 0.1 | 1.0 |
| --- | --- |
| `result.confidence` | `result.score`. It is not a probability |
| `Resolver.auto(confidence_threshold=...)` | `min_tier=` on a call |
| `parse(text, confidence_threshold=0.8)` | `parse(text, min_score=0.8)` |
| `rk.configure(default_to="iso3")`, `Resolver.auto(default_to="iso3")` | `rk.to("iso3")`, `Resolver.auto().to("iso3")` |
| `resolve(text, as_result=True)` | `resolve(text)` |
| `on_missing=` | `on_no_value=` |
| `bulk(not_found="null")` | `bulk(on_no_match="null")` |
| `bulk(not_found="UNKNOWN")` | `bulk(fill_value="UNKNOWN")`, which also fills ambiguous rows |
| `bulk(output="frame")` | `bulk().unnest()` |
| `Resolver.auto(routing_mode=...)` | Leave it out. Every loaded domain is searched, and `domain=` limits a call |
| `context={"languages": [...]}` | Leave it out. Names in every language are searched |
| `suggest(text, context=...)` | `domain=` or `entity_type=` |
| `resolver.members_of("EU")` | `resolver.group("EU").countries()` |
| `resolver.is_member("France", "EU")` | `resolver.group("EU").contains("France")` |
| `resolver.known_groups()` | `resolver.groups()` |
| The modules `org.providers` and `org.lenders`, and their types | `org.institutions` and `org.institution` |

### Calls that now raise

- An unknown name in `to=` raises `UnknownOutputError` before any lookup. It used to raise `UnknownCodeSystemError`, and only when something matched. Both are `ValueError`.
- `resolve(to=...)` and `snap(to=...)` raise `OutputMissingError` when the entity has no value for the output. For `None`, use `rk.to("numeric", on_no_value="null").resolve(...)`.
- `resolve(to=...)` raises `ResolutionError` when the lookup fails or runs out of time. It used to return `None`.
- `bulk(context={"country": ["FR", "DE"]})` raises `ValueError`. A list is one value for every row, so in 0.1 nothing matched. Pass a pandas or polars `Series` to give each row its own country.
- A context key that the searched data cannot apply raises `UnknownContextKeyError`. An unknown type or parent gives a warning.
- `rk.download()` raises `DownloadError` in place of the errors of `requests`.
- `RESOLVEKIT_OFFLINE` and `RESOLVEKIT_AUTO_DOWNLOAD` raise `EnvironmentVariableError` for a value that is not a yes or a no. `RESOLVEKIT_OFFLINE=True` used to be ignored.

`except ResolverError` catches every error of the package, and `ResolvekitWarning` is the class of every warning.

## You load your own data

### Answers that change without an error

- A column called `flag` or `numeric` in your data is what `to=` returns. It used to return the built-in value or `None`.
- `attributes` in `context=` filters your own records. It used to be ignored.
- Your names and codes are found beside the bundled data, also when they are misspelt. If a name of yours is also the code of a country, the result is ambiguous.
- A new entity from `augment()` without an ID of its own gets an ID such as `my_data/<hash>-0` in place of `my_data/0`. Name an ID column if you store the IDs.

### Data to change

- Two records with the same ID raise `RecordsError`. Put the aliases of one entity in a list, in one record.
- A column named in `attrs`, `add_attrs` or `add_aliases` must be in the data.
- A code or attribute cannot have the name of a built-in output, such as `name` or `aliases`. Rename it, for example with `codes={"my_name": "name"}`.

`RecordsError` lists every record that cannot be used, so one run shows all of them.

## You review columns

`Corrections` replaces `Crosswalk`. It holds only the answers that a person gave, and reads the review file itself, so there is no second file. A resolver opened with it follows the answers in every call:

```python
import resolvekit as rk
from resolvekit import Resolver
from resolvekit.capabilities import Corrections

rk.bulk(values=["Congo", "France"]).to_review("review.csv")
# Fill in the chosen column.
resolver = Resolver.auto(capabilities=[Corrections.from_csv("review.csv")])
resolver.bulk(values=["Congo", "France"], to="iso3")
```

| 0.1 | 1.0 |
| --- | --- |
| `result.to_crosswalk(review="review.csv")` | `Corrections.from_csv("review.csv")` |
| `Crosswalk.from_csv(path)` | `Corrections.from_csv(path)`, which also reads the files of `Crosswalk.to_csv()` |
| `Crosswalk.from_dict({"X": rk.IGNORE})` | `Corrections({"X": Reject()})` |
| `bulk(values, crosswalk=crosswalk)` | `Resolver.auto(capabilities=[corrections]).bulk(values)` |
| `CrosswalkError`, from `bulk()` | `CorrectionsError`, when the resolver opens |

A crosswalk also held the exact matches of the first run, so a later data release did not change them. A review file does not hold them. To keep an answer fixed, write it in the file.

To use the corrections in `rk.bulk()` and in the pandas and polars accessors, open a block with `rk.override(resolver)`. The answers also change `parse()`, so read prose with a resolver that has none.

`to_review()` now also lists spelling corrections and other matches that are not exact, and keeps the rows that a person filled in. [How to reconcile a column](reconcile-a-column-with-review.md) has all the steps.

## You store results, recipes or bundles

- Stored entity IDs of organizations: 365 IDs have a replacement. The old ones still work as input, and results give the new ones. Store the new ones when you next write the data: `rk.entity(old_id).entity_id`.
- Stored results: rename `confidence` to `score`. A result ignores fields that it does not have, so the old name is lost without an error. The key `trace` is gone from `to_dict()` and `to_json()`.
- Review files of 0.1 still work, in `to_review()` and in `Corrections.from_csv()`. New files have `cand_1_score` in place of `cand_1_conf`, and start with a byte order mark. Read them in Python with `encoding="utf-8-sig"`.
- Recipes and bundles are new in 1.0. Save again any that you wrote with a development version.

## You wrote your own matching

[`Capability`](write-your-own-capability.md) is the supported way to add your own matching. Write `match()` for answers that are certain and `search()` for scored candidates.

The names in `resolvekit.extensions`, such as `CandidateSource`, `Constraint` and `Scorer`, can change in any release. If you keep using them:

- A `CandidateSource` declares `tier`, and each `CandidateEvidence` has a `match_tier`. Remove `reason_code` and `supports()`.
- Replace `requires_existing_candidates` with `phase = SourcePhase.RERANK`.
- Override `should_stop()` in place of `PipelineConfig`.
- `confidence_band` is `score_band`, and `ConfidenceBand` is `ScoreBand`.
- An `EntityStore` implements `code_systems()` and `attribute_names()`.

The changelog lists the changes to `resolvekit.builder` and `resolvekit.calibration`.

## See also

- [Reconcile a column with a review](reconcile-a-column-with-review.md)
- [Work with country groups](resolve-group-membership.md)
- [Errors and their codes](../reference/api.md#errors)
