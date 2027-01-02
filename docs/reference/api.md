# Module-level API

The functions below are the primary entry point for most use cases. Lookups use the [active resolver](#default). By default, ResolveKit creates a shared resolver on first use. Use [`override()`](#override) to select one for a single operation. Import convention throughout this reference:

```python
import resolvekit as rk
```

!!! note
    **`within()` and `related()`** are not module-level functions. Call them on a `Resolver` instance: `rk.default().within(...)`, or build one with `Resolver.auto()`. See the [`Resolver` reference](resolver.md).

---

## Functions { #functions }

### `resolve` { #resolve }

```python
rk.resolve(
    text: str,
    *,
    to: str | list[str] | None = None,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict | None = None,
    from_system: str | None = None,
    include_entity: bool = True,
    timeout: float | None = None,
    min_tier: Literal["exact", "fts"] | None = None,
    prefer_types: str | Collection[str] | None = UNSET,
) -> ResolutionResult | Any
```

Resolve a text string or code against all loaded modules.

**Parameters**

| Name | Meaning |
|---|---|
| `text` | The string to resolve. Can be a name, spelling variant, or code. `None` is a text without a match. |
| `to` | Pivot the resolved entity to a specific representation. `None` (default) returns a `ResolutionResult`. When set to a code system name (`"iso3"`, `"iso2"`, `"name"`, `"flag"`, `"aliases"`, `"dcid"`, etc.), or an attribute name, returns the pivot value directly. If loaded data has a code or attribute called `flag` or `numeric`, it replaces the built-in output for every entity. A list such as `["iso3", "name"]` is a fallback chain that returns the first value the entity has. Both forms raise [`OutputMissingError`](#outputmissingerror) when the entity has no value. For `None` instead, use [`rk.to(..., on_no_value="null")`](#to). |
| `domain` | Restrict resolution to one or more domains (`"geo"`, `"org"`, or a list). `"org"` includes the [bodies with member countries](../explanation/entities-and-modules.md#org-organizational-entities), such as the UN and the EU, whose records are in `geo`. Leave it out to search every domain. An empty list raises `ValueError`, here and in every other function. |
| `context` | Resolution hints as a [`ResolutionContext`](#resolutioncontext) or a plain `dict`. Dict shorthand keys: `country` (ISO alpha-2/alpha-3 or a country name like `"France"`), `entity_types`, `parent_ids`, `attributes`, `as_of`, `hints`. Unknown keys, and keys that none of the searched domains can apply, raise [`UnknownContextKeyError`](#unknowncontextkeyerror). |
| `from_system` | Treat `text` as a code in this system (e.g. `"iso2"`, `"iso3"`, `"dcid"`, `"wikidata"`). Skips name-matching. |
| `include_entity` | Populate `result.entity`. Defaults to `True` at the module level for notebook ergonomics. Set to `False` in pipelines where you don't need the full entity. `.iso2`, `.iso3`, `.name` and `.flag` then read it from the resolver when you use them. |
| `timeout` | Maximum seconds before the pipeline is cut short. `None` = no limit. |
| `min_tier` | Weakest kind of match to accept. `"exact"` accepts codes and names, including aliases. `"fts"` adds names with more or fewer words than the text. Spelling corrections and [suggestions](#capability) never qualify. Weaker candidates are dropped, and an input with none left returns no match with the reason `below_min_tier`. `None` (default) accepts every match. Any other value raises `ValueError`. |
| `prefer_types` | Entity type, or a collection of them, that breaks a tie, such as `"org.institution"`. An ambiguous result resolves when exactly one entity that carries the query as a code or name has one of these types or a subtype. A misspelt name counts only when the spelling correction alone gives one entity and the corrected name is ambiguous. A type that no loaded module has does nothing and raises a `ResolvekitWarning`. Other results do not change. When omitted, the resolver's [`PreferTypes`](../how-to/configure-matching.md#prefer-an-entity-type) capability applies. `None` leaves ties unbroken. |

**Returns**

- A [`ResolutionResult`](#resolutionresult) without `to`.
- The pivot value directly (typically `str | None`) when `to` is set. It is `None` without a match.

**Warns** With `to=`, a [`ResolvekitWarning`](#resolvekitwarning) names the entity when the text was read by correcting its spelling, because the output does not show it. Without `to=`, read `is_spelling_correction` of the result. Pass `min_tier="fts"` or a stricter tier to refuse corrections.

**Raises**

- [`OutputMissingError`](#outputmissingerror) when the entity has no value for the requested output.
- [`UnknownOutputError`](#unknownoutputerror) when nothing loaded has a code system or attribute named in `to`. The name is checked before the lookup, so the text need not match.
- [`AmbiguousResolutionError`](#ambiguousresolutionerror) when `to` is set and the result is ambiguous, and without `to` when several entities have the code in `from_system` and `prefer_types` does not choose one. `bulk()` gives such a row the status `ambiguous`.
- [`ResolutionError`](#resolutionerror) when an output was requested and the lookup failed. Exceeding `timeout` raises its subclass [`ResolutionTimeoutError`](#resolutiontimeouterror).

**Example — full result**

```python
>>> rk.resolve("Germany")
ResolutionResult(status='resolved', entity_id='country/DEU', score=0.95, pack_id='geo')
```

**Example — pivot**

```python
>>> rk.resolve("DE", from_system="iso2", to="flag")
'🇩🇪'
```

---

### `resolve_id` { #resolve-id }

```python
rk.resolve_id(
    text: str,
    *,
    on_ambiguous: Literal["raise", "null", "best"] = "raise",
    from_system: str | None = None,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict | None = None,
    timeout: float | None = None,
    min_tier: Literal["exact", "fts"] | None = None,
    prefer_types: str | Collection[str] | None = UNSET,
) -> str | None
```

Resolve text and return the entity ID string, or `None` on no match.

**Parameters**

| Name | Meaning |
|---|---|
| `text` | Text or code to resolve. |
| `on_ambiguous` | What to do when multiple entities match. `"raise"` (default) raises [`AmbiguousResolutionError`](#ambiguousresolutionerror); `"null"` returns `None`; `"best"` returns the top candidate's ID, or `None` if [no candidate can be the best](../how-to/handle-ambiguous-matches.md#best-take-the-top-candidate). |
| `from_system` | Force input to be interpreted as a code in this system. |
| `domain` | Restrict to one or more domains. |
| `context` | Resolution hints. |
| `timeout` | Maximum seconds. |
| `min_tier` | Weakest kind of match to accept, as in [`resolve`](#resolve). `on_ambiguous="best"` picks among the candidates that qualify. |
| `prefer_types` | Entity types that break a tie, as in [`resolve`](#resolve). Applied before `on_ambiguous`. |

**Returns** `str | None` — entity ID, or `None` when no match (or ambiguous with `on_ambiguous="null"`).

**Warns** A [`ResolvekitWarning`](#resolvekitwarning) names the entity when the text was read by correcting its spelling, as in [`resolve`](#resolve) with `to=`.

**Raises** [`AmbiguousResolutionError`](#ambiguousresolutionerror) when `on_ambiguous="raise"` and the query is ambiguous.

**Example**

```python
>>> rk.resolve_id("United States")
'country/USA'
>>> rk.resolve_id("Cote dIvoire")
'country/CIV'
>>> rk.resolve_id("Congo", on_ambiguous="null")   # ambiguous → None
None
>>> rk.resolve_id("Congo", on_ambiguous="best")
'country/COD'
```

---

### `bulk` { #bulk }

```python
rk.bulk(
    values: list | tuple | dict | pd.Series | pl.Series | np.ndarray,
    *,
    to: str | list[str] | None = None,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict | None = None,
    from_system: str | None = None,
    on_no_match: Literal["warn", "null", "raise"] = "warn",
    on_ambiguous: Literal["warn", "null", "raise", "best"] = "warn",
    on_no_value: Literal["warn", "null", "raise"] = "warn",
    on_error: Literal["raise", "warn", "null", "keep"] = "raise",
    fill_value: str | None = None,
    min_tier: Literal["exact", "fts"] | None = None,
    prefer_types: str | Collection[str] | None = UNSET,
    timeout: float | None = None,
) -> BulkResult | list | tuple | dict | np.ndarray | pd.Series | pl.Series
```

Resolve a collection of values. Identical inputs are deduplicated automatically before the pipeline runs, so repeated values don't multiply the work.

Without `to` the call returns a [`BulkResult`](#bulkresult), which holds the result of every row. With `to` it returns the values in the shape of the input. It then issues one `ResolvekitWarning` that counts the rows without a value by cause, and names the texts that were read by correcting the spelling.

See [how to clean a DataFrame column](../how-to/clean-a-dataframe-column.md) for the automatic path, and [how to reconcile a column with a review](../how-to/reconcile-a-column-with-review.md) for the values that need a person.

**Parameters**

| Name | Meaning |
|---|---|
| `values` | Input collection. Accepts a list, tuple, `dict`, pandas `Series`, polars `Series`, or NumPy array. A `dict` resolves its values and returns a same-keyed dict. `Added in v0.1.` |
| `to` | Pivot each resolved entity. `None` (default) returns a [`BulkResult`](#bulkresult). When set to a code system name, returns the native input shape (e.g. `pd.Series`) of pivot values; rows without a value become `None`. A list such as `["iso3", "name"]` is a fallback chain: each row gets the first value its entity has, in the same shape. A Polars column of text has the type `String`. |
| `on_no_match`, `on_ambiguous`, `on_no_value`, `on_error` | What happens to a row without a value, by cause. See [Policies](#bulk-policies). `on_no_value` needs `to`. Any other value raises `ValueError`. |
| `domain` | Domain filter, broadcast to every row. |
| `context` | Resolution hints as a [`ResolutionContext`](#resolutioncontext) or a plain `dict`, broadcast to every row. A dict value that is a `pd.Series`, `pl.Series` or NumPy array has one value for each row, by position. If it is a `pd.Series` with another index than the values, it raises `ValueError`. A list is one value for every row, as in `resolve()`, and a list for a key that takes one value, such as `country`, raises `ValueError`. In a column of `entity_types` or `parent_ids`, a cell is one text or a list. A blank text or a missing value in such a column gives its row no value for that key. The context of a row whose own text is blank is not read. When `as_of` is a column, a row without a date gets no date filter, and a warning counts such rows. A date that cannot be read raises `ValueError` with the number of such rows and the position of the first, or follows `on_error`. A text in a `country` column that names no country, or several, raises `ValueError` with the position of the first such row, or follows `on_error`. The result of such a row has the reason `invalid_context`, and `explain().applied_rules` says what is wrong. A row before the first date of a group in `parent_ids` has no match and follows `on_no_match`. One `as_of` for the call raises [`GroupCoverageError`](#groupcoverageerror). A parent name that several groups share raises `AmbiguousGroupError` in any row, whatever `on_error` is. Dict shorthand keys: `country`, `entity_types`, `parent_ids`, `attributes`, `as_of`, `hints`. A column can also be a value inside `attributes` or `hints`, as in `{"attributes": {"country": df["country"]}}`, and an empty cell gives that row no filter on the attribute. Unknown keys, and keys that none of the searched domains can apply, raise [`UnknownContextKeyError`](#unknowncontextkeyerror). |
| `from_system` | Treat every value as a code in this system. |
| `fill_value` | Text for every row that has an input and would give `None`, whatever the cause, such as `"UNKNOWN"`. Empty inputs, and texts that [`Corrections`](#corrections) ignores, stay `None`. A filled row is still counted in the warning. Needs `to`. |
| `min_tier` | Weakest kind of match to accept in every row, as in [`resolve`](#resolve). A row below it follows `on_no_match`. |
| `prefer_types` | Entity types that break a tie in every row, as in [`resolve`](#resolve). Applied before `on_ambiguous`. |
| `timeout` | Soft time budget in seconds, shared by all rows. Rows not reached in time are errors with the reason `timeout` and follow `on_error`, so the default raises [`ResolutionTimeoutError`](#resolutiontimeouterror). Rows finished in time, and repeats of them, are kept. Your own capabilities can be asked about all rows first, so if the budget ends during those calls no row is matched. `None` gives each row the resolver's `default_timeout`, if set. |

**Returns**

- When `to` is set: the native shape (e.g. `pd.Series`, or a same-keyed `dict` for dict input) of pivot values. A pandas column of names, codes, or a fallback list has the text dtype of your pandas version, whatever its values: `str` from pandas 3, and `string` before. `None` in this page is then NaN or `pandas.NA`, which `isna()` finds. A column of an attribute has the dtype `object`, because an attribute can hold any type. So does a column in which `on_error="keep"` kept an input that is not text.
- When `to=None`: a [`BulkResult`](#bulkresult).

<a id="bulk-policies"></a>**Policies**

Each cause of a missing value has a policy. A column does not stop for one row unless you pass `"raise"`, or its lookup failed.

| Cause | Policy | `"raise"` gives | Other value |
|---|---|---|---|
| No match | `on_no_match` | [`ResolutionError`](#resolutionerror) | |
| Several possible entities | `on_ambiguous` | `AmbiguousResolutionError` | `"best"` takes the top-ranked candidate, and [leaves out some](../how-to/handle-ambiguous-matches.md#best-take-the-top-candidate) |
| A match without the output | `on_no_value` | [`OutputMissingError`](#outputmissingerror) | |
| A lookup that failed | `on_error` | the error (default) | `"keep"` gives the input value |

`"warn"` gives `None` and counts the row in the warning. `"null"` gives `None` and leaves the row out of the warning. Without `to`, nothing is counted and `"warn"` equals `"null"`. Empty inputs, and texts that [`Corrections`](#corrections) ignores, give `None` and are never counted.

The warning also counts two kinds of rows that have a value and need a check: those read by correcting the spelling, and those read as a code, such as "IT" as Italy. A text that is also the name of its entity, such as "UNICEF", is not counted. A column in which every value is a code is not counted, unless the codes are numbers. With `from_system`, no code is counted.

**Example — pandas Series with pivot**

```python
>>> import pandas as pd
>>> rk.bulk(
...     pd.Series(["United States", "Brasil", "Cote dIvoire", "zzznotacountry"]),
...     to="iso3",
... )
0    USA
1    BRA
2    CIV
3    NaN
dtype: str
```

**Example — list with a fill value**

```python
>>> rk.bulk(["Germany", "zzz"], to="iso3", fill_value="UNKNOWN")
['DEU', 'UNKNOWN']
```

**Example — dict input (same keys back)**

```python
>>> rk.bulk({"hq": "France", "branch": "France", "other": "Germany"}, to="iso3")
{'hq': 'FRA', 'branch': 'FRA', 'other': 'DEU'}
```

---

### `snap` { #snap }

```python
rk.snap(
    *,
    query: str,
    candidates: list[str],
    max_distance: float = 0.5,
    to: str | list[str] | type[EntityRecord] | None = None,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict | None = None,
    timeout: float | None = None,
) -> str | None  # with to=: the output, or None
```

Return the closest matching candidate from a caller-supplied list, as written there, or `None` when no candidate is accepted.

`snap` is for constrained matching: you already know the valid options and want to map a messy input onto one of them. It differs from `resolve`, which searches the full installed catalog.

A candidate that equals the query is the answer, without a look-up. Letter case, spaces, quotation marks around the text, full-width letters and the form of an apostrophe or dash do not count, and "3.0" equals "3". This holds for labels that name nothing, such as "Other", and for `"Congo"` in `["Congo", "DR Congo"]`. Of several equal candidates, an identical one is returned, or else the first. `max_distance` does not apply. A filter in `domain` or `context` still does: a candidate gives `None` if it is the ID, a code or a name only of entities outside it. With `to=`, the answer is `None` when the candidate names no entity or several.

**Parameters**

| Name | Meaning |
|---|---|
| `query` | The string to match. |
| `candidates` | Entity IDs or names to match against (e.g. `["country/TZA", "country/ZMB"]`). `None` and NaN are skipped, and a number is read as its text. |
| `max_distance` | How loose the match may be, from 0 to 1. Default `0.5`. A match needs a score of at least `1 - max_distance`. Up to the default, the match must also be the answer of `resolve()`. Where `resolve()` finds several entities that it cannot tell apart, the only one among `candidates` is accepted. So is a part of a name that a search finds in no other loaded name ("Papua"), and a name of a record of your own with words cut short ("Univ of Nairobi"). A larger value gives the closest candidate although `resolve()` would not give it. |
| `to` | Output of the matched entity (same semantics as `resolve`). Omit it for the candidate. For the entity ID, pass [`EntityRecord`](#entityrecord) and read `entity_id`. |
| `domain` | Domain filter. |
| `context` | Resolution hints. |
| `timeout` | Time budget in seconds for the whole call, including the candidate labels and the context. `None` gives each label, and a country name in `context`, the resolver's `default_timeout`, if set. |

**Returns** The best matching candidate as written in `candidates`, or its output for `to`. If several candidates name the matched entity, the first of them is returned. When the query is a name or code of several candidates, the answer is the one `resolve()` would choose if only the candidates existed. `None` when no candidate is close enough, or when that choice is ambiguous, such as `"Congo"` with both Congos, or when several inexact candidates are equally close.

**Warns** A [`ResolvekitWarning`](#resolvekitwarning) names the entity when the query was read by correcting its spelling.

**Raises** [`OutputMissingError`](#outputmissingerror) when the matched entity has no value for `to`, [`ResolutionTimeoutError`](#resolutiontimeouterror) when `timeout` runs out, and [`ResolutionError`](#resolutionerror) when the lookup of a candidate label fails, or when nothing matches and part of the search failed.

**Example**

```python
>>> rk.snap(query="Tanzanya", candidates=["Tanzania", "Zambia", "Kenya"])
'Tanzania'
>>> rk.snap(query="Tanzanya", candidates=["country/TZA", "country/ZMB", "country/KEN"])
'country/TZA'
>>> match = rk.snap(query="Tanzanya", candidates=["Tanzania", "Kenya"], to=rk.EntityRecord)
>>> match.entity_id  # match is None when no candidate is accepted
'country/TZA'
>>> rk.snap(query="Zzzzzzz", candidates=["country/TZA", "country/ZMB", "country/KEN"])
None
```

!!! note "Candidate forms"
    `candidates` accepts entity IDs (e.g. `"country/TZA"`), plain labels (e.g. `"Tanzania"`), or a mix. Labels are resolved to entities first, and a label that names nothing can only be the answer to a query that equals it.

    An ambiguous label counts as every entity that it can name. A query for one of them gives `None`, unless another candidate names that entity clearly: "The Congo" with `["Congo", "DR Congo"]` gives `None`, and "Zaire" gives "DR Congo".

    `"NA"` as a candidate is the ISO code of Namibia. As a query it is a missing value, and matches only a candidate `"NA"`.

    `snap()` does not use [`Corrections`](#corrections).

---

### `entities` { #entities }

*Added in v1.0.1.*

```python
rk.entities(
    entity_type: str | list[str],
    *,
    as_of: date | str | None = None,
    to: str | None = None,
) -> list[EntityRecord] | list[str | int | float | bool | None]
```

List the entities of a type, sorted by ID.

```python
rk.entities("geo.country", to="iso3")        # ['ABW', 'AFG', 'AGO', ...]
rk.entities("org.institution", to="name")
```

**Parameters**

| Name | Meaning |
|---|---|
| `entity_type` | One type or a list of them, with their subtypes. `"geo"` and `"org"` stand for their types, as in `entity_types` of a [context](#resolutioncontext). [`Resolver.available_entity_types()`](resolver.md#available_entity_types) has all of them. A type that no loaded module has raises a `ResolvekitWarning`. A place that one module has as a city and another as an administrative area is listed for both types. An empty list, a blank type and a renamed type raise `ValueError`. |
| `as_of` | The day on which the entities are valid. `None` means today, so Czechoslovakia is listed only for an earlier day. |
| `to` | A code system, an attribute or a name to return, such as `"iso3"`. `None` returns records. |

**Returns** Records, or with `to=` one value for each entity, which is `None` where the entity has none. An unknown output, or one that is a list, raises [`UnknownOutputError`](#unknownoutputerror).

For the entities in a region or a group, use [`Resolver.within()`](../how-to/list-entities-in-a-region.md).

---

### `entity` { #entity }

```python
rk.entity(
    text_or_id: str | int | float | None,
    *,
    domain: str | list[str] | None = None,
    from_system: str | None = None,
) -> EntityRecord | None
```

Look up a fully hydrated [`EntityRecord`](#entityrecord) by name, entity ID, or code. Returns `None` when no match is found.

**Parameters**

| Name | Meaning |
|---|---|
| `text_or_id` | Name, entity ID or code (e.g. `"France"`, `"country/FRA"` or `"FRA"`). Numbers are read as in [`resolve`](#resolve). `None` and blank text match nothing. |
| `domain` | Domain filter. |
| `from_system` | Treat `text_or_id` as a code in this system (e.g. `"iso2"`, `"iso3"`, `"dcid"`, `"wikidata"`). |

A code system that no loaded pack has raises [`UnknownCodeSystemError`](#unknowncodesystemerror). A code that matches nothing returns `None`. With `from_system=`, the entity is the one that [`resolve()`](#resolve) finds for the same code. [`PreferTypes`](../how-to/configure-matching.md#prefer-an-entity-type) breaks no ties here.

**Returns** [`EntityRecord`](#entityrecord) or `None`.

**Raises** [`AmbiguousResolutionError`](#ambiguousresolutionerror) when the text could mean several entities, such as `"Congo"`.

**Example**

```python
>>> rk.entity("France").entity_id
'country/FRA'
>>> rk.entity("JP", from_system="iso2").canonical_name
'Japan'
>>> rk.entity("Q30", from_system="wikidata").entity_id
'country/USA'
```

---

### `group` { #group }

```python
rk.group(name: str, *, source: str | None = None, as_of: date | str | None = None) -> Group
```

Return one group, such as the EU or the UN's "Africa".

| Name | Meaning |
|---|---|
| `name` | A name, abbreviation or entity ID, in any case. "the" and words for members can stand around it, as in "the EU" and "members of ASEAN", and "G 7" is read as "G7". Spelling is not corrected. The entity ID of a region, such as the one that `resolve_id("Africa")` returns, opens the group of that region. |
| `source` | A publisher (`"OECD"`), a published list (`"World Bank income groups"`) or a list ID. |
| `as_of` | The date to read the members on, as a `date`, a `numpy.datetime64` or an ISO string. Default: today. A year, a month or a week raises `ValueError`, also as a `numpy.datetime64`. A group with fixed members ignores it with a `ResolvekitWarning`. |

**Returns** a [`Group`](#group-class).

**Raises** [`GroupNotFoundError`](#groupnotfounderror), [`AmbiguousGroupError`](#ambiguousgrouperror), [`UnknownGroupSourceError`](#unknowngroupsourceerror) or [`GroupCoverageError`](#groupcoverageerror).

A list whose source does not allow every use gives a [`GroupTermsWarning`](#grouptermswarning).

```python
rk.group("EU").countries(to="iso3")           # ['AUT', 'BEL', 'BGR', ...]
rk.group("Africa", source="OECD")
# <Group Africa | OECD DAC regions, Code list version 1.7 | 56 countries and territories, 8 other lines | 8 other definitions, see groups("Africa")>
```

See [Work with country groups](../how-to/resolve-group-membership.md).

---

### `groups` { #groups }

```python
rk.groups(
    name: str | None = None,
    *,
    source: str | None = None,
    member: str | None = None,
    as_of: date | str | None = None,
    reuse: Literal["open", "restricted", "unstated"] | None = None,
) -> GroupList
```

List the groups that match every argument given. With no argument, list them all.

| Name | Meaning |
|---|---|
| `name` | As in [`group`](#group). |
| `source` | As in [`group`](#group). |
| `member` | A country or other entity, by name, code of letters or entity ID, or a publisher's own name or code for a line that is not a country, such as `"Indus Basin"`. Keeps the groups it is in on the date. `"CHI"` is the World Bank's line for the Channel Islands. A code that is also a code of a country in your data raises `AmbiguousResolutionError`. |
| `as_of` | As in [`group`](#group). Lists that start later are left out with a `ResolvekitWarning`. |
| `reuse` | What the terms of the source must allow, as in [`Group.reuse`](#group-class). Groups in your own data have no terms and are left out. With `name` or `source`, a `ResolvekitWarning` names the lists that are left out and their terms. Any other value raises `ValueError`. |

**Returns** a [`GroupList`](#grouplist). `groups()` gives no `GroupTermsWarning`, and neither do the methods of its groups. `within()` with one of them does.

**Raises** the errors of [`group`](#group) except `AmbiguousGroupError`, and [`EntityNotFoundError`](#entitynotfounderror) or [`AmbiguousResolutionError`](#ambiguousresolutionerror) for `member`.

```python
rk.groups("Africa")
rk.groups(member="Kenya", source="World Bank")
rk.groups("Africa", reuse="open")
```

---

### `group_of` { #group-of }

```python
rk.group_of(
    values,
    *,
    source: str,
    as_of: date | str | None = None,    # or a column of dates
    from_system: str | None = None,
)
```

Return the name of the group that holds each value, in one published list.

| Name | Meaning |
|---|---|
| `values` | One value, or a column in any shape that [`bulk`](#bulk) takes. Read as in [`Group.contains`](#group-class). `"YUG"` and `"SUN"` are read as the country that the World Bank's list had on the date. |
| `source` | A list that has each country in one group at most, such as `"World Bank income groups"`. A list with one group, such as `"EU Member states"`, tells who was a member. |
| `as_of` | One date, or a column or tuple with one date for each value, matched by position. Takes dates, datetimes, `numpy.datetime64` and ISO strings, and pandas columns with Arrow types. Default: today. World Bank income groups are the ones in force on the date, see [data years](../how-to/resolve-group-membership.md#world-bank-income-groups-by-data-year). |
| `from_system` | Code system of the values. Needed for codes that are numbers. |

**Returns** a name or `None` for one value. A column gives the same shape, with the index and name kept. In pandas it has the text dtype that [`bulk`](#bulk) gives.

One `ResolvekitWarning` counts the rows that have no group because of their value or their date, or because the publisher puts the country in no group. A list with one group gives `None` for other countries without a warning. The warning also names the values that were read by correcting their spelling, and the publisher's codes that are codes of another member in your data too. A name that several places share gets a group if all of them are in the same one. A list whose source does not allow every use gives a [`GroupTermsWarning`](#grouptermswarning).

**Raises**

- [`UnknownGroupSourceError`](#unknowngroupsourceerror) when nothing has the name in `source`.
- [`GroupCoverageError`](#groupcoverageerror) when one date is given and the list starts later. In a column, such rows are `None`, with a warning.
- `ValueError` when `source` has several lists or one that has a country in two groups, when a value is a number without `from_system`, or when `as_of` is a year, a month, a week, no date, or a column of another length or, for two pandas `Series`, with another index.
- `TypeError` when `as_of` holds something that is no date, such as a pandas `Period`. A missing date is `None`, NaN, NaT or `pandas.NA`, and its row is `None`, with a warning.
- [`UnknownCodeSystemError`](#unknowncodesystemerror) when nothing loaded has `from_system`.

```python
rk.group_of(["Kenya", "France"], source="World Bank income groups")
# ['Lower middle income', 'High income']
rk.group_of("Kenya", source="World Bank income groups", as_of="2010-12-31")
# 'Low income'
rk.group_of(["France", "United Kingdom"], source="EU Member states", as_of=["2018-01-01", "2024-01-01"])
# ['European Union', None]
```

See [Label a table with the group of each country](../how-to/resolve-group-membership.md#label-a-table-with-the-group-of-each-country).

---

### `modules` { #modules }

```python
rk.modules() -> list[ModuleInfo]
```

Return the full module catalog, sorted by `module_id`.

Each entry carries identity metadata and cache state. Bundled modules are always `is_available=True`. Remote modules are `is_available=True` only when their data is on disk. The default resolver leaves out remote modules, available or not. Name them in [`Resolver.from_modules()`](resolver.md#resolverfrom_modulesmodule_ids) to load them.

!!! note
    On a fresh `pip install`, all six remote geo modules (`geo.admin1` through `geo.cities`) report `is_available=False` until you call [`download`](#download).

**Example**

```python
>>> [(m.module_id, m.distribution, m.is_available) for m in rk.modules()]
[
  ('geo.admin1', 'remote', False),
  ('geo.admin2', 'remote', False),
  ...
  ('geo.countries', 'bundled', True),
  ('org.companies', 'bundled', True),
  ...
]
```

**`ModuleInfo` fields**

| Field | Type | Meaning |
|---|---|---|
| `module_id` | `str` | Dot-separated identifier, e.g. `"geo.countries"`. |
| `domain` | `str` | Domain pack ID, e.g. `"geo"`. |
| `entity_types` | `tuple[str, ...]` | Entity types this module covers. |
| `distribution` | `"bundled" | "remote"` | How the data ships. |
| `is_available` | `bool` | Whether data is usable now without a download. |
| `size_mb` | `float | None` | Uncompressed on-disk size. `None` for uncached remote modules. |
| `download_size_mb` | `float | None` | Compressed download size. `None` for bundled modules. |
| `remote_url` | `str | None` | Download URL. |
| `data_version` | `str | None` | CalVer string for the module's data, e.g. `"2026.12"`. |
| `cache_path` | `Path | None` | On-disk path when cached; `None` otherwise. |

---

### `download` { #download }

```python
rk.download(target: str, *, force: bool = False) -> dict[str, Path]
```

Download remote module data to the local cache. The default resolver does not load it. Name the modules that you need, as in `Resolver.from_modules(module_ids=["geo.countries", "geo.cities"])`.

**Parameters**

| Name | Meaning |
|---|---|
| `target` | Module ID (`"geo.cities"`) or domain (`"geo"`) to download all modules in that domain. |
| `force` | Re-download even if already cached. Default `False`. |

**Returns** `dict[str, Path]` mapping `module_id` → `cache_path` for each downloaded module.

See [managing data packs](../how-to/work-offline-and-manage-data-packs.md) for download patterns and offline configuration.

---

### `download_all` { #download-all }

```python
rk.download_all(*, force: bool = False) -> dict[str, Path]
```

Download all installed remote modules. They load only when named, as with [`download`](#download).

**Parameters**

| Name | Meaning |
|---|---|
| `force` | Re-download even if already cached. Default `False`. |

**Returns** `dict[str, Path]` mapping `module_id` → `cache_path`.

---

### `configure` { #configure }

```python
rk.configure(
    *,
    auto_download: bool | None = None,
    cache_dir: str | Path | None = None,
) -> None
```

Update process-wide settings and discard the process default. The next lookup outside an override opens a new one with the new configuration. The old one is not closed: a resolver, view or group obtained from it keeps working, and its connections are released when nothing uses it. A result needs its resolver to be alive for `explain()`, and for shortcuts such as `iso3` when its `entity` is not populated. [`reset()`](#reset) closes it.

**Parameters**

| Name | Meaning |
|---|---|
| `auto_download` | When `True`, opening a resolver that names a remote module downloads its data if it is missing. The default resolver names none. `None` uses `RESOLVEKIT_AUTO_DOWNLOAD`, and `False` when it is unset. |
| `cache_dir` | Custom directory for cached remote data. |

`configure()` does not set the output of a lookup. Passing `default_to` or `on_missing` raises `TypeError`. Use [`to()`](#to).

**Example**

```python
import resolvekit as rk

rk.configure(cache_dir="./packs", auto_download=True)
rk.to("iso3").resolve("France")  # → "FRA"
```

---

### `to` { #to }

```python
rk.to(
    output: str | list[str],
    *,
    on_no_value: Literal["auto", "null", "raise"] = "auto",
) -> OutputView
```

Return an [`OutputView`](#outputview) bound to the given output spec, using the resolver active when you call `rk.to()`.

All resolution methods on the returned view apply `output` automatically — no need to pass `to=` on every call. The view is a lightweight forwarding object; it holds a reference to the same underlying resolver.

**Parameters**

| Name | Meaning |
|---|---|
| `output` | Target code system, attribute or name variant (e.g. `"iso3"`, `["iso3", "name"]`, `"name:fr"`). The name grammar accepts `name`, `name:<lang>`, `name:<kind>`, and optionally `name:<kind>:<script>`. `<kind>` ∈ {`canonical`, `alias`, `endonym`, `exonym`, `acronym`} (`abbr` is accepted as an alias for `acronym`). Kind tokens resolve only for packs that carry the corresponding name kind; the bundled packs provide canonical names, per-language names (`en`, `fr`, `es`, `de`, `ru`, `ja`, `it`, `pt`, `zh`, `ar`, `sw`), and aliases. For a country, `name:<lang>` in a language other than English is its CLDR name. Former countries have no CLDR name, so they give another stored name or none. |
| `on_no_value` | What to do with a match that has no value for the output. `"auto"` (default) = raise [`OutputMissingError`](#outputmissingerror) for scalar `resolve()`/`snap()`, and `"warn"` for `bulk()`; `"raise"` = always raise; `"null"` = always return `None`. |

**Returns** — [`OutputView`](#outputview).

**Raises**

- **`UnknownOutputError`** — When `output` contains a malformed token or names an unknown code system or attribute.

**Example**

```python
import resolvekit as rk

iso3 = rk.to("iso3")
iso3.resolve("France")          # → "FRA"
iso3.resolve_id("France")       # → "country/FRA"  (entity ID, not pivoted)
iso3.bulk(["France", "Germany"])  # → ["FRA", "DEU"]
```

---

### `clear_cache` { #clear-cache }

```python
rk.clear_cache(target: str | None = None) -> None
```

Remove cached module data from disk.

**Parameters**

| Name | Meaning |
|---|---|
| `target` | Module ID to clear, or `None` to clear all. |

---

### `reset` { #reset }

```python
rk.reset() -> None
```

Close and discard the process default. The next lookup outside an override constructs a fresh one via `Resolver.auto()`. Module-level calls that other threads have in progress still finish, and the last one closes the resolver. A resolver, view or Polars expression obtained before does not work afterwards. A group does.

---

### `warm` { #warm }

```python
rk.warm() -> None
```

Open the index of names in the active resolver now and block until it is ready. Calling it again returns immediately. Thread-safe.

By default, `Resolver` construction starts a background daemon thread that opens the [index of names](../explanation/how-resolution-works.md#the-index-of-names), so the cost does not land on the first query. `warm()` is for servers and batch jobs that need the resolver to be fully ready before processing begins.

`Resolver.warm()` is the same operation on an explicit resolver instance:

```python
from resolvekit import Resolver

r = Resolver.auto()
r.warm()          # block here until the index is ready
r.resolve("France")   # no index-build latency
```

The module-level call warms the active resolver, creating the process default if needed.

```python
import resolvekit as rk

rk.warm()           # open the index of the active resolver
rk.resolve("France")  # ready immediately
```

To skip background warm-up entirely and keep construction fully lazy, pass `warm=False` to any constructor:

```python
r = Resolver.auto(warm=False)
r = Resolver.from_modules(module_ids=["geo.countries", "geo.admin1"], warm=False)
```

The default data and the large geographic packs come with a prepared index. For other data, the first process builds the index and keeps it under `<cache-dir>/names/` (see [`configure(cache_dir=...)`](#configure)), and later processes read it from there. resolvekit builds a new one when the data or its version changes. If the cache directory is read-only, each process builds its own.

---

### `default` { #default }

```python
rk.default() -> Resolver
```

Return the innermost active override. Otherwise return the shared [`Resolver`](resolver.md), creating it on first use and reusing it until `reset()` or `configure()` is called.

---

### `override` { #override }

```python
with rk.Resolver.lite() as countries:
    with rk.override(countries):
        assert rk.resolve("France", to="iso3") == "FRA"
```

`rk.override(resolver)` temporarily selects an open resolver for lookups in the current Python context. It yields that resolver and restores the previous binding on exit. The caller owns the resolver and must keep it open until all lookups finish. See [Override the default resolver](../how-to/override-the-default-resolver.md) for async tasks, lazy expressions and forked processes.

---

### `suggest` { #suggest }

```python
rk.suggest(
    prefix: str,
    *,
    top_k: int = 10,
    domain: str | list[str] | None = None,
    entity_type: str | list[str] | None = None,
    to: str | list[str] | None = None,
    fuzzy: Literal["auto", "always", "never"] = "auto",
    context: ResolutionContext | dict | None = None,
    timeout: float | None = None,
) -> list[SuggestionResult]
```

Return a ranked typeahead suggestion list for `prefix`. Delegates to [`Resolver.suggest`](resolver.md#resolversuggest) on the active resolver.

**Parameters**

| Name | Meaning |
|---|---|
| `prefix` | Partial query string. Required. |
| `top_k` | Maximum suggestions to return. Clamped to `[1, 100]`. Default `10`. |
| `domain` | Domain, as in [`resolve`](#resolve). A dotted name raises `ValueError` — pass it via `entity_type=` instead. |
| `entity_type` | Entity types to return, with their subtypes (`"geo.country"`, `["geo.country", "geo.region"]`, `"geo"`). A type that no loaded module has matches nothing and raises a `ResolvekitWarning`. An empty list, a blank type or a renamed type raises `ValueError`, also for an empty `prefix`. |
| `to` | Output code system or name variant for the `display` field (`"iso3"`, `"name:fr"`), or an attribute. An unknown name raises [`UnknownOutputError`](#unknownoutputerror). `None` renders `display` from `canonical_name`. |
| `fuzzy` | `"auto"` (default), `"always"`, or `"never"`. |
| `context` | Hints for your own [rerankers](../how-to/rerank-candidates.md), as `{"hints": {...}}`. |
| `timeout` | Per-call time budget in seconds. Exceeding it returns partial results, which can be an empty list, with a `ResolvekitWarning`. A [reranker](../how-to/rerank-candidates.md#when-a-reranker-fails) that is running is not interrupted. The first text in Arabic letters reads the Arabic words of the data, which can overrun the budget: about two seconds with 100,000 Arabic names. `0` returns `[]`. `None` = the resolver's `default_timeout`, if set. |

**Returns** — `list[SuggestionResult]`, sorted best-first, length at most `top_k`. Never raises a verdict; an empty list means no suggestions.

A domain that is not loaded raises `UnknownDomainError`, and an unknown `fuzzy` raises `ValueError`. A `context` with filters raises `TypeError`. Narrow the suggestions with `domain` or `entity_type`.

**Example**

```python
import resolvekit as rk

for s in rk.suggest("unit", top_k=3):
    print(s.canonical_name, s.entity_id)
```

---

### `parse` { #parse }

```python
rk.parse(
    text: str,
    *,
    to: str | list[str] | None = None,
    include_nil: bool = False,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict | None = None,
    min_score: float | None = None,
    correct_spelling: bool = False,
    timeout: float | None = None,
) -> ParseResult
```

Extract and link every pack-known entity mention in free text, returning character offsets and a score for each span. Detection is dictionary-first over the loaded packs. The guide lists the rules for [text in capitals](../how-to/extract-entities-from-text.md#text-in-capitals), for [phrases such as "New Jersey"](../how-to/extract-entities-from-text.md#phrases-that-hold-a-countrys-name) and for [text without spaces](../how-to/extract-entities-from-text.md#text-without-spaces).

**Parameters**

| Name | Meaning |
|---|---|
| `text` | Free-text input to scan. |
| `to` | Pivot each resolved entity to a code system, name variant or attribute (e.g. `"iso3"`, `"name:fr"`). An unknown name raises [`UnknownOutputError`](#unknownoutputerror). The pivot value is stored in `ParsedEntity.output`. |
| `include_nil` | When `True`, spans that were detected and not linked are included in the result with `status="no_match"` instead of going to `dropped_spans`. Default `False`. |
| `domain` | Restrict entity matching to one or more domains. |
| `context` | Resolution hints broadcast to every candidate span. |
| `min_score` | Minimum score to accept a match. `None` accepts every match. |
| `correct_spelling` | When `True`, also find [misspelt country names](../how-to/extract-entities-from-text.md#find-misspelt-country-names) such as "bangladseh", marked with `is_spelling_correction`. Default `False`. |
| `timeout` | Soft per-call time budget in seconds. Mentions linked in time are kept and [`timed_out`](#parseresult) is set. `None` = no limit, whatever the resolver's `default_timeout`. |

**Returns** [`ParseResult`](#parseresult).

**Raises** `TypeError` when `text` is neither text nor a number. A missing value has no mentions.

**Example**

```python
import resolvekit as rk

result = rk.parse("The summit in Nairobi gathered leaders from Kenya, Uganda and the United States.")
for e in result:
    if e.entity_id:
        print(f"{e.surface!r} [{e.start}:{e.end}] -> {e.entity_id} ({e.entity_type}) {e.score:.2f}")
# 'Kenya' [44:49] -> country/KEN (geo.country) 0.95
# 'Uganda' [51:57] -> country/UGA (geo.country) 0.95
# 'the United States' [62:79] -> country/USA (geo.country) 0.95

# Nairobi is NOT detected on a fresh install — cities are a remote pack, not bundled.
[(d.surface, d.reason) for d in result.dropped_spans]   # e.g. [('and', 'code_case_mismatch'), ('in', 'deny_list')]

# Pivot each linked entity to a code:
[(e.surface, e.output) for e in rk.parse("Travel from France to Brazil", to="iso3")]
# [('France', 'FRA'), ('Brazil', 'BRA')]
```

---

### `parse_bulk` { #parse-bulk }

```python
rk.parse_bulk(
    values: list[str] | tuple | pd.Series | pl.Series,
    *,
    to: str | list[str] | None = None,
    include_nil: bool = False,
    domain: str | list[str] | None = None,
    context: ResolutionContext | dict | None = None,
    min_score: float | None = None,
    correct_spelling: bool = False,
    timeout: float | None = None,
) -> ParseResult
```

Extract entities from a collection of text strings. Each `ParsedEntity` carries a `row_idx` field identifying its source row.

**Parameters**

| Name | Meaning |
|---|---|
| `values` | Collection of text strings to scan. Accepts a list, tuple, NumPy array, pandas `Series`, or polars `Series`. |
| `to` | Pivot each resolved entity, with the same names as in [`parse`](#parse). Stored in `ParsedEntity.output`. |
| `include_nil` | Include spans that were detected and not linked. Default `False`. |
| `domain` | Domain filter, broadcast to every row. |
| `context` | Resolution hints, broadcast to every row. |
| `min_score` | Minimum score to accept a match. `None` accepts every match. |
| `correct_spelling` | Also find misspelt country names in every row. Default `False`. |
| `timeout` | Soft time budget in seconds, shared by all rows. Mentions linked in time are kept and [`timed_out`](#parseresult) is set, in which case later rows may be missing. `None` = no limit, whatever the resolver's `default_timeout`. |

**Returns** [`ParseResult`](#parseresult).

**Raises**

- **`TypeError`** — When `values` is not a list, tuple, dict, NumPy array, pandas `Series` or polars `Series`, or holds a value that is neither text nor a number. A missing value (`None`, NaN, NaT or `pandas.NA`) has no mentions.

**Example**

```python
import resolvekit as rk

df = rk.parse_bulk(["Visited Kenya and Peru", "Meeting in Japan"]).to_dataframe()
list(df.columns)
# ['row_idx', 'surface', 'entity_id', 'entity_type', 'pack_id', 'status', 'score', 'start', 'end', 'to', 'is_spelling_correction']
```

---

## Models { #models }

### `ResolutionResult` { #resolutionresult }

Frozen Pydantic model. Returned by `resolve()` (when `to` is not set) and by the `Resolver` class methods.

**Fields**

| Field | Type | Meaning |
|---|---|---|
| `status` | [`ResolutionStatus`](#resolutionstatus) | Always set — never `None`. |
| `entity_id` | `str | None` | Resolved entity ID (e.g. `"country/USA"`). Present only when `status == RESOLVED`. |
| `score` | `float | None` | Score in `[0, 1]`. A `NO_MATCH` result can carry the score of its closest candidate. |
| `entity` | [`EntityRecord`](#entityrecord) `| None` | Populated when `include_entity=True`. |
| `pack_id` | `str | None` | Domain pack that produced the result (e.g. `"geo"`). |
| `match_tier` | `str | None` | How the match was found: `"exact_code"`, `"exact_name"`, `"fts"` (the name has more or fewer words), `"fuzzy"` (a corrected spelling), or `"suggested"` (a candidate that a [`Capability`](#capability) accepted or chose). Without a match, it is the tier of the closest candidate. |
| `is_spelling_correction` | `bool` | `True` when the match was reached only after correcting the query's spelling or, for places and organizations, adding its missing accents. `match_tier` is then `"fuzzy"`. Each `CandidateSummary` has the same field. |
| `candidates` | `tuple[CandidateSummary, ...]` | Top candidates (up to 10), including the winner on a resolved result. The answer comes first in a resolved result. In an ambiguous one, the candidates that may be the answer come first. A later candidate can therefore have a higher score. |
| `candidates_complete` | `bool` | `False` when the result is ambiguous and `candidates` leaves out an entity that the text can mean, as for `"Ministry of Finance"`. Otherwise it is `True`, also for a `NO_MATCH`, whose near misses are only the closest names. `Added in v1.0.1.` |
| `reasons` | `tuple[str, ...]` | Reason codes explaining the outcome (e.g. `("exact_code_match",)`). An `error` result has one for each kind of failure, and any other result has one. [`Capability`](#capability) lists the codes that your own capabilities add. |
| `query_text` | `str | None` | The original input text as seen by the resolver. For a mention from `parse()` with other apostrophes or dashes than the stored name, it can differ from `surface`, which has the text of the document: `Guinea–Bissau` is looked up as `Guinea-Bissau`. |

**Convenience properties**

`.iso2`, `.iso3`, `.name` and `.flag` use `entity`. When it is not populated, the first of them that you use reads the entity from the resolver, once per result, and `entity` stays `None`. They return `None` when there is no match, or when the entity has no such code. On a resolved result they raise [`ResolutionError`](#resolutionerror) if the entity cannot be read: the resolver is closed or no longer referenced, or the result was loaded from JSON or a pickle.

Two results are equal if all the fields above are equal, so a result loaded from JSON or a pickle equals its original.

| Property | Returns |
|---|---|
| `.iso2` | ISO 3166-1 alpha-2 code |
| `.iso3` | ISO 3166-1 alpha-3 code |
| `.name` | Canonical name |
| `.flag` | Flag emoji |
| `.is_resolved` | `True` when `status == RESOLVED` |
| `.is_ambiguous` | `True` when `status == AMBIGUOUS` |
| `.best_candidate` | Highest-scoring `CandidateSummary`, or `None` |

**Methods**

| Method | Returns | Meaning |
|---|---|---|
| `.top_candidates(n=3)` | `tuple[CandidateSummary, ...]` | The first *n* of `candidates`. |
| `.explain(verbosity="standard")` | `Scorecard` | Re-run with full tracing. Verbosity: [`"minimal"`, `"standard"`, `"full"`](../explanation/scores.md#inspecting-a-decision), not case-sensitive. Raises `ExplainNotAvailableError` on detached results. |
| `.to_dict()` | `dict` | A dict of JSON values, with dates as ISO 8601 text. |
| `.to_json(indent=None)` | `str` | JSON string. |

**Example**

```python
>>> r = rk.resolve("United States")
>>> r.status
<ResolutionStatus.RESOLVED: 'resolved'>
>>> r.entity_id
'country/USA'
>>> r.score
0.95
>>> r.is_resolved
True
>>> r.reasons
(<ReasonCode.EXACT_NAME_MATCH: 'exact_name_match'>,)
```

**Explain**

```python
>>> print(r.explain(verbosity="full").as_text())
Resolution Scorecard
============================================================
Query: "United States"
Normalized: "united states"
Status: RESOLVED
Entity: country/USA
Score: 95.0%
Reasons: exact_name_match
Primary Source: exact_name
Pack: geo
Match Tier: exact_name
...
```

When `min_tier`, `prefer_types` or `PreferTypes` changed the outcome, the scorecard describes the decision before the rule. `Scorecard.applied_rules` lists what the rule did, and the text, Markdown and HTML forms show it as "Rule Applied". For a `bulk()` row before the first date of a group in `parent_ids`, the scorecard has the result, and `applied_rules` names the group and the date. When the reasons include `filtered_by_constraint`, it names the filters that removed candidates, also for a lookup with `from_system=`, says which value a candidate has for an attribute that did not fit, and gives the dates of a record with the name or code that is not valid on `as_of`. If a filter removed the answer of a capability, it names the filter and the capability. The filter `domain` stands for the argument `domain=`. If a capability in `ForDomain` names an entity of another domain, it names both domains. For a text without a match that is a code but is not read as one, such as `"BiH"`, it says why. If the time ran out while a method of a capability was running, it names the method, the capability and the seconds. The list is empty when none of this applies.

`Scorecard.capability_answers` lists what each of your [capabilities](../how-to/write-your-own-capability.md) answered, as in `"register: id 'custom/1'"` or `"register: rejected"`. Without `explain()`, `result.candidates[0].top_evidence[0].source_name` is the name of the capability that gave the answer.

```python
>>> r = rk.resolve("Frnace", min_tier="exact")
>>> r.explain().applied_rules
['min_tier="exact" refused country/FRA. It matched at tier fuzzy, by correcting the spelling. The result is no match.']
>>> r = rk.resolve("CDC", prefer_types="org.data_source")
>>> r.explain().applied_rules
['prefer_types="org.data_source" chose dc/s/UsCentersForDiseaseControlAndPreventionCdc over org/oecd:agency:GBR:2.']
```

---

### `EntityRecord` { #entityrecord }

Frozen Pydantic model. Domain-neutral entity representation.

**Fields**

| Field | Type | Meaning |
|---|---|---|
| `entity_id` | `str` | Unique identifier, e.g. `"country/DEU"`. |
| `entity_type` | `str` | Type string, e.g. `"geo.country"`. |
| `canonical_name` | `str` | Primary display name. |
| `names` | `list[NameRecord]` | All name records, including aliases in multiple languages. |
| `codes` | `list[CodeRecord]` | Code identifiers (ISO, Wikidata, DCID, etc.). |
| `relations` | `list[RelationRecord]` | Relations to other entities (containment, membership). |
| `attributes` | `dict[str, str | int | float | bool]` | Your own attribute columns, and `centroid_lat` and `centroid_lon` of the bundled countries. |
| `prominence` | `float | None` | Weight from 0 to 1 that ranks entities with the same name. `None` in your own data. |
| `country_code` | `str | None` | ISO alpha-2 code of the country that a place is in, or a subdivision code that starts with it. For a company it is the country it is registered in, for a national agency the donor country, for a statistics office or another public data source the country of its government, and for a party the United States or Puerto Rico. A place that two countries claim has the one in its ISO 3166-2 code, such as Ukraine for Crimea. `None` for about 120 places, most of them former areas, and for international bodies, foundations, lotteries, other data sources and your own data. |
| `valid_from`, `valid_until` | `date | None` | The first day on which the entity is valid, and the first day on which it no longer is. Records of your own get them from [`valid_from=` and `valid_until=`](../how-to/bring-your-own-data.md#records-with-dates). |

**Convenience properties**

| Property | Returns |
|---|---|
| `.name` | Same as `canonical_name`. |
| `.iso2` | ISO 3166-1 alpha-2 code, or `None`. |
| `.iso3` | ISO 3166-1 alpha-3 code, or `None`. |
| `.numeric` | ISO 3166-1 numeric code string, or `None`. |
| `.flag` | Flag emoji derived from `iso2`, or `None`. |
| `.continent` | Continent name from `attributes`, or `None`. A bundled country has its region in UN M.49, so both the United States and Brazil are in the `Americas`. A few entries, such as Metropolitan France, have none. |
| `.aliases` | The names other than the canonical one, in declaration order. |
| `.codes_dict` | `{system: value}` mapping from all `CodeRecord` entries. |

**Methods**

| Method | Returns | Meaning |
|---|---|---|
| `.code(system)` | `str | None` | Code value for a named system, e.g. `.code("wikidata")`. |
| `.attribute(key, default=None)` | `Any` | Attribute by key, with optional default. |
| `.to(system)` | `Any` | Pivot to a code system or computed property. A stored `flag` or `numeric` comes first, and an entity without one gives the computed value. Raises `UnknownCodeSystemError` if the system isn't recognized. |

**Example**

```python
>>> e = rk.entity("Germany")
>>> e.entity_id
'country/DEU'
>>> e.iso3
'DEU'
>>> e.code("wikidata")
'Q183'
>>> e.aliases[:3]
['Alemanha', 'Alemania', 'Allemagne']
>>> e.attribute("centroid_lat")
'51.165691'
```

**Reading relations**

```python
>>> e = rk.entity("Germany")
>>> [(r.relation_type, r.target_id) for r in e.relations]
[('contained_in', 'm49/155')]
```

The published groups of a country, such as NATO, are not relations. List them with [`groups(member="Germany")`](#groups).

Each edge exposes `.relation_type`, `.target_id`, `.valid_from`, and `.valid_until`. Its class, `RelationRecord`, is in `resolvekit.types`.

**Traversing relations**

Reading `entity.relations` and calling `rk.entity(rel.target_id)` directly can return `None` — some `target_id` values (e.g. `"WesternEurope"`, `"geoId/06"`) don't resolve in the bundled packs. Use `Resolver.related()` to get resolved entities only:

```python
r = rk.default()
parents = r.related("country/DEU", relation="contained_in")
for parent in parents:
    print(parent.canonical_name)
```

Unresolvable targets are omitted. To see which targets are dangling, use `r.diagnostics.unresolved_relations()`:

```python
for edge in r.diagnostics.unresolved_relations("country/DEU", relation="contained_in"):
    print(edge["target_id"], "is dangling")
```

See [The entity graph](../explanation/knowledge-graph.md) for the full edge-type vocabulary and traversal recipes.

---

### `Group` { #group-class }

One group on one date, from [`group()`](#group) or [`groups()`](#groups).

| Attribute | Type | Meaning |
|---|---|---|
| `.id` | `str` | Entity ID, such as `"EuropeanUnion"`. |
| `.name` | `str` | The publisher's name for the group. |
| `.publisher` | `str` | Who publishes it. For a group in your own data, the module ID. |
| `.list_name` | `str \| None` | The published list it is in. |
| `.edition` | `str \| None` | The edition of the list. |
| `.code` | `str \| None` | The publisher's code for the group. |
| `.as_of` | `date \| None` | The date asked for. |
| `.url`, `.licence` | `str \| None` | Where the list is published, and its licence. |
| `.reuse` | `str \| None` | What the terms of the source allow. `"open"` is any use, including commercial use, with credit at most. `"restricted"` asks for permission for some use. `"unstated"` means that the source gives no terms. None for a group in your own data. It reports the terms, and resolvekit does not judge whether they apply to your use. |
| `.read_on` | `date \| None` | The day on which the source was read. |
| `.citation` | `str` | The publisher, list, edition, size, address and licence. A last sentence counts the members that your own data adds. |

A printed group shows its terms if its source is not open.

**`countries(*, to=None)`** returns the countries and territories as entity IDs, or as the code or name in `to=`. A country without the code is left out with a `ResolvekitWarning`.

**`members(*, to=None)`** also returns the lines that are not countries, after the countries. A line that no loaded pack has is given by the publisher's code. With `to=`, values are text, and a member without one raises [`OutputMissingError`](#outputmissingerror).

**`history(*, to=None)`** returns every period of membership that the list records, whatever the date of the group. Each one is a `Membership`, a named tuple with `member`, `valid_from` and `valid_until`. `member` is what `members(to=)` returns, with the same error for a missing code. `valid_from` is `None` where the list does not give the day. The member then belongs to the group from the first date of the list. Periods that ended before that date can be missing. `valid_until` is the first day after membership, and `None` for a current member. The order is by `valid_from`, then `member`, with undated periods first.

**`contains(values, *, from_system=None)`** returns whether each value is a member. One value gives a `bool`. A column, in any shape that [`bulk`](#bulk) takes, gives the same shape, with the index and name kept and booleans inside. A missing value is `False`.

A value is read as an entity ID, then as the publisher's own name or code, then as a name that `members(to="name")` returns for a group of the list, then as [`bulk`](#bulk) reads it. A value that is still unknown is tried in the code system of the list, so the OECD's groups recognize the OECD's codes. When a country and another kind of place share a name, the country is used. With `from_system=`, values are read only as codes of that system. A number without it raises `ValueError`.

A name that several places share is `True` if all of them are members, such as "Congo" in the African Union.

One `ResolvekitWarning` counts the rows that are `False` for a reason other than being in another country: the value was not recognized, could mean several places, is something other than a country, is a line for no single country, or is a country that the list leaves out although another definition of the group has it, such as Kosovo in the UN's Europe. For a line or a left-out country, the warning gives the call that opens a definition that counts it. It also names the values that were read by correcting their spelling, and the publisher's codes that are codes of another member in your data too.

A code system that nothing loaded has raises [`UnknownCodeSystemError`](#unknowncodesystemerror).

All rows are compared with the members on the date of the group. For a date in each row, use [`group_of`](#group-of) with a list that has one group.

### `GroupList` { #grouplist }

A read-only sequence of [`Group`](#group-class) objects. It prints as a table with the call that opens each group and the terms of its source, in the "Reuse" column. A long list prints one row for each published list. `.citation` has one line for each list, with its address and licence.

### `OutputView` { #outputview }

Frozen dataclass. Returned by [`rk.to()`](#to) and [`Resolver.to()`](resolver.md#resolver-to). Binds a fixed output spec to a resolver so every call through it returns the configured representation without repeating `to=`.

```python
from resolvekit import Resolver

view = Resolver.auto().to("iso3")
view.resolve("France")       # → "FRA"
view.resolve_id("France")    # → "country/FRA"  (entity ID, never pivoted)
view.bulk(["France", "Germany"])  # → ["FRA", "DEU"]
```

**Methods**

| Method | Returns | Notes |
|---|---|---|
| `.resolve(text, *, domain=None, context=None, from_system=None, timeout=None, min_tier=None, prefer_types=UNSET)` | `str \| None` | Applies the bound spec. For a `ResolutionResult`, call `resolve()` on the resolver. |
| `.resolve_id(text, *, on_ambiguous="raise", from_system=None, domain=None, context=None, timeout=None, min_tier=None, prefer_types=UNSET)` | `str \| None` | Always returns entity ID — the bound output spec has no effect here. |
| `.bulk(values, *, domain=None, context=None, from_system=None, on_no_match="warn", on_ambiguous="warn", on_no_value=None, on_error="raise", fill_value=None, min_tier=None, prefer_types=UNSET, timeout=None)` | native shape | Applies the bound spec to every row. `on_no_value=None` uses the policy of the view. |
| `.snap(*, query, candidates, max_distance=0.5, domain=None, context=None, timeout=None)` | `str \| None` | Returns the closest match pivoted to the bound output. |

`OutputView` is the return type of `rk.to()` and `Resolver.to()`. For annotations, import it from `resolvekit.types`.

---

### `ResolutionContext` { #resolutioncontext }

Frozen Pydantic model. Pass to any resolution function to narrow or constrain matching.

```python
from resolvekit import ResolutionContext
```

**Fields**

| Field | Type | Meaning |
|---|---|---|
| `as_of` | `date | None` | Resolve against entities valid at this date. Give a `date`, a `datetime`, a `numpy.datetime64` or an ISO string. A time of day is left out. A number, a year, a month or a week raises `ValueError`. For your own records, see [Records with dates](../how-to/bring-your-own-data.md#records-with-dates). |
| `entity_types` | `frozenset[str] | None` | Restrict to specific entity types (e.g. `{"geo.country"}`), with their subtypes. `"geo"` and `"org"` stand for every type that `domain=` finds with that name. Must be a collection. A bare string, a blank type and a renamed type raise `ValueError`. An empty collection is no filter. A type that no loaded module has raises a `ResolvekitWarning`. |
| `parent_ids` | `list[str] | None` | Restrict to entities contained within these parent IDs, which leaves out the parents themselves, by the same rule as [`within()`](resolver.md): a territory is within its sovereign's country, but not within that country's regions, unions or statistical groups. Validity dates of containment links are ignored. The ID or the name of a group, such as `"EuropeanUnion"` or `"NATO"`, stands for its members on `as_of`, or today. The name of a region follows the rule of [`within()`](resolver.md#what-the-name-of-a-region-means), and its ID means the entity with that ID. An `as_of` before the published list starts raises `GroupCoverageError`, except in `suggest()`, which does not filter by context. A country ID such as `"country/KEN"` also excludes the national aid agencies of other donors. Multilateral agencies and other organizations are still matched. A group whose source does not allow every use gives a [`GroupTermsWarning`](#grouptermswarning), except in `suggest()`. |
| `country` | `str | None` | ISO 3166-1 country code hint — alpha-2 (`"US"`) or alpha-3 (`"USA"`). Restricts places to the country itself and what is inside it, and chooses between national agencies with the same name. It does not leave out companies: compare `entity.country_code` for that. With `parent_ids` as well, a place has to pass both. A code that no loaded country has matches no place. `"UK"`, `"EL"` and `"UAE"` stand for `"GB"`, `"GR"` and `"AE"`, and withdrawn codes such as `"YU"` for the country that had them. In a dict, an empty country is no filter. |
| `attributes` | `dict` | Restrict to records whose stored attributes equal these values. A list accepts any of its values. A Series or an array has one value for each row, so only `bulk()` takes it, and one lookup raises `ValueError`. A record without the attribute does not pass. In a dict, an empty value is no filter. |
| `hints` | `dict` | Values for your own [capabilities](#capability), each a text, a number or a boolean. They restrict nothing by themselves. A key that no capability declares in `hint_keys` raises [`UnknownContextKeyError`](#unknowncontextkeyerror). |

An entity type, attribute name or parent ID that nothing loaded has, or a country code that no loaded country has, raises a `ResolvekitWarning` when a resolver looks up text with the context. See [Refine resolution with context hints](../how-to/refine-resolution-with-context.md).

**Methods**

| Method | Returns | Meaning |
|---|---|---|
| `.replace(**updates)` | `ResolutionContext` | Return a new instance with specified fields updated. Full validation is run on the result. |

**Example**

```python
>>> from datetime import date
>>> from resolvekit import ResolutionContext
>>> ctx = ResolutionContext(country="US", entity_types={"geo.admin1"})
>>> ctx.replace(as_of=date(2020, 1, 1))
ResolutionContext(as_of=datetime.date(2020, 1, 1), entity_types=frozenset({'geo.admin1'}), parent_ids=None, country='US', attributes={}, hints={})
```

---

### `BulkResult` { #bulkresult }

Frozen dataclass. Returned by `bulk()` when `to=None`.

**Attributes**

| Attribute | Type | Meaning |
|---|---|---|
| `values` | `Any` | The `ResolutionResult` of each row in the shape of the input (`pd.Series`, `pl.Series`, `list`, etc.), and `None` for a row without a match. |
| `source` | `Sequence[ResolutionResult]` | Per-row `ResolutionResult` instances. |
| `kind` | `"pandas" | "polars" | "numpy" | "list" | "tuple" | "dict"` | Which native shape is in `values`. `"dict"` when `bulk` was called with a `dict`. |

**Methods**

| Method | Returns | Meaning |
|---|---|---|
| `.summary()` | `ResolutionSummary` | Counts of the rows. `total` is the sum of `resolved`, `ambiguous`, `no_match`, `error`, `blank` (rows without text) and `ignored` (texts that [`Corrections`](#corrections), or a [`Capability`](#capability) with `overrides_stored`, settled as naming no entity). `corrected` counts the resolved rows whose spelling was corrected, and is part of `resolved`. |
| `.failures` | `BulkResult` | Sub-result with the rows that were not resolved. Rows that `summary()` counts as `blank` or `ignored` are left out. A pandas column keeps its index. |
| `.unnest()` | `pd.DataFrame | pl.DataFrame | list[dict]` | Flatten `source` into columns: `status`, `entity_id`, `score`, `pack_id`, `query_text`, `match_tier`, `is_spelling_correction`, `match_reason`. The tier is `None` for a row without an entity. A row that `on_ambiguous="best"` settled has its entity, and the status `ambiguous`. `match_reason` is the [reason code](#resolutionresult) of every row, such as `capability_match` for an answer from [`Corrections`](#corrections). A row can have several, separated by `"; "`. A row that `summary()` counts as `blank` has the status `no_match` and no `query_text`. A pandas result keeps the index of `values`. |
| `.to(target, *, on_no_value="warn", fill_value=None)` | native shape | The column that `bulk(to=target)` gives, without resolving again. `target` is a name or a fallback list. The policies given to `bulk()` hold, so a row that `on_ambiguous="best"` settled gives its value. The warning counts only matches without a value. Raises [`ResolverClosedError`](#resolverclosederror) when the resolver is closed or gone, as after unpickling. |
| `.to_list()` | `list` | Convert `values` to a plain Python list. |
| `.to_pandas()` | `pd.Series` | Convert to pandas. Raises `ImportError` if pandas isn't installed. |
| `.to_polars()` | `pl.Series` | Convert to polars. |
| `.to_review(path, *, top_n=3, min_tier="exact")` | `None` | Write each value that needs a decision to a CSV, with up to `top_n` candidates. These are the ambiguous values, the values with no match, and the resolved values whose match is weaker than `min_tier`. A resolved row lists its current match first and gives its tier in `match_tier`. A value resolved under several contexts has a row for each. If no value needs a decision, a new file holds only the header. If `path` is a review file already, its rows with a choice, a note, or text in an added column are kept, and the chosen entity stays among the candidates with the name that it had. Candidates with the same name have their country, parent or type in brackets after it. A cell that starts with `=`, `+`, `-` or `@` gets an apostrophe before it, which `to_review()` and `Corrections.from_csv()` remove. Warns for records from `from_records()` without `id=`, whose IDs follow the row order. `Added in v0.1.` |
| `.explain(verbosity="standard")` | `list[Scorecard | None]` | Scorecards for every row; `None` for detached rows. |

`BulkResult` supports `len()`, iteration, and integer/slice indexing (over `source`).

**Review round-trip**

```python
>>> from resolvekit.capabilities import Corrections
>>> result = rk.bulk(["France", "Congo", "Atlantis"])
>>> result.to_review("review.csv")          # writes Congo (ambiguous) + Atlantis (no match)
>>> # ... a human fills the `chosen` column ...
>>> resolver = rk.Resolver.auto(capabilities=[Corrections.from_csv("review.csv")])
>>> resolver.bulk(["France", "Congo", "Atlantis"], to="iso3")
['FRA', 'COG', None]
```

`min_tier` has the same meaning as in [`resolve`](#resolve). `"exact"` (default) leaves out rows that matched a code or name as typed, or that a [`Capability`](#capability) answered with `match()`. `"fts"` also leaves out names with more or fewer words than the text. Spelling corrections go to review. `None` leaves out every resolved row except suggestions from a [`Capability`](#capability). A row that [`Corrections`](#corrections) decided is left out at every `min_tier`.

A tie settled by `prefer_types` is left out, unless the name was misspelt. A tie settled in favour of a group, such as `European Union`, has no tier of its own, so the group's own match is judged: it is left out when the group matched exactly.

See [how to reconcile a column with a review](../how-to/reconcile-a-column-with-review.md) for the full workflow and CSV formats.

**Example**

```python
>>> import pandas as pd
>>> br = rk.bulk(pd.Series(["Germany", "France", "zzznotacountry"]), to=None)
>>> br
<BulkResult total=3 resolved=2 no_match=1 ambiguous=0 error=0 kind='pandas'>
>>> br.summary()
ResolutionSummary(total=3, resolved=2, ambiguous=0, no_match=1, error=0, blank=0, ignored=0, corrected=0)
>>> br.unnest()[["status", "entity_id", "score"]]
     status    entity_id  score
0  resolved  country/DEU   0.95
1  resolved  country/FRA   0.95
2  no_match          NaN         NaN
```

---

### `ParseResult` { #parseresult }

Returned by [`parse()`](#parse) and [`parse_bulk()`](#parse-bulk). Iterable over [`ParsedEntity`](#parsedentity) instances.

**Attributes**

| Attribute | Type | Meaning |
|---|---|---|
| `entities` | `list[ParsedEntity]` | The mentions, in the order of the rows and of the text. |
| `dropped_spans` | `list[DroppedSpan]` | Spans detected but not emitted as entities. `DroppedSpan` is a `NamedTuple` with fields `surface`, `start`, `end`, `pack_id`, `reason` — where `reason` is one of `short_input`, `sentinel`, `word_boundary`, `below_threshold`, `deny_list`, `code_case_mismatch`, `continent_excluded`, `lookup_failed`, `capability_failed` when a [`Capability`](#capability) failed, `capability_rejected` when one rejected the text, or `spelling_unconfirmed` for a correction that does not lead to the entity it was found for. |
| `timed_out` | `bool` | `True` when `timeout=` cut the parse short. Mentions may be missing. After `parse_bulk()` later rows may be missing too, and a skipped row looks the same as one without mentions. |

**Methods**

| Method | Returns | Meaning |
|---|---|---|
| `__iter__` | `Iterator[ParsedEntity]` | Iterate over linked entities. |
| `__len__` | `int` | Number of linked entities. |
| `.summary()` | `ResolutionSummary` | Number of mentions by status, with the fields of [`BulkResult.summary()`](#bulkresult). |
| `.to_dataframe()` | `pd.DataFrame` | Columns: `row_idx`, `surface`, `entity_id`, `entity_type`, `pack_id`, `status`, `score`, `start`, `end`, `to` and `is_spelling_correction`. `row_idx` is left out for `parse()`. Requires `pandas`. |

---

### `ParsedEntity` { #parsedentity }

Represents a single entity mention extracted by [`parse()`](#parse) or [`parse_bulk()`](#parse-bulk).

**Fields**

| Field | Type | Meaning |
|---|---|---|
| `surface` | `str` | The literal text span as it appears in the input. |
| `start` | `int` | Start character offset (inclusive). |
| `end` | `int` | End character offset (exclusive). |
| `entity_id` | `str | None` | Resolved entity ID, e.g. `"country/KEN"`. |
| `entity_type` | `str | None` | Entity type, e.g. `"geo.country"`. |
| `pack_id` | `str | None` | Domain pack that produced the match. |
| `status` | `str` | Resolution status string (e.g. `"resolved"`, `"no_match"`). |
| `score` | `float | None` | Score in `[0, 1]`. |
| `resolution` | `ResolutionResult | None` | Full resolution result — call `.resolution.explain()` for a detailed scorecard. |
| `output` | `Any` | The `to=` pivot value, or `None` when `to` was not set. |
| `row_idx` | `int | None` | Source-row index when produced by `parse_bulk()`; `None` for single-text `parse()`. |
| `is_spelling_correction` | `bool` | `True` when `surface` is a name typed without its accents, or a misspelt name found by `correct_spelling=True`. `False` for stored names and codes. |

---

### `ResolutionStatus` { #resolutionstatus }

`StrEnum` with four values. Every `ResolutionResult.status` is one of these — it's never `None`.

| Value | String | Meaning |
|---|---|---|
| `RESOLVED` | `"resolved"` | One entity matched. |
| `AMBIGUOUS` | `"ambiguous"` | Multiple plausible matches, none dominant. |
| `NO_MATCH` | `"no_match"` | No name matched. `candidates` can hold the closest ones. |
| `ERROR` | `"error"` | The lookup failed, for example by a timeout, an internal error or a failed capability. A lookup that searches several domains fails when any of them fails, even if another found a match. If only part of a domain's search fails, such as the full-text search, a match stands and a text without a match is an error. |

---

### `SuggestionResult` { #suggestionresult }

Frozen Pydantic model. One ranked suggestion returned by [`Resolver.suggest()`](resolver.md#resolversuggest). `suggest()` returns a `list[SuggestionResult]`, best-first. Import the type from `resolvekit.types`:

```python
from resolvekit.types import MatchClass, SuggestionResult
```

**Fields**

| Field | Type | Meaning |
|---|---|---|
| `entity_id` | `str` | The matched entity ID, e.g. `"country/USA"`. |
| `canonical_name` | `str | None` | The entity's canonical name. |
| `entity_type` | `str | None` | Entity type string, e.g. `"geo.country"`. |
| `pack_id` | `str | None` | Pack that produced the candidate. |
| `match_class` | [`MatchClass`](#matchclass) | How the candidate was found. |
| `fuzzy_score` | `float | None` | Raw RapidFuzz `partial_ratio` (0–100). `None` unless `match_class == FUZZY`. Not comparable with `score`. |
| `ranking_quality` | `"ranked" | "unranked"` | Whether prominence helps to order this entity type. `"ranked"` in the `geo` domain for countries, subregions, regions, continental unions, cities and `geo.admin1` to `geo.admin5`. `"unranked"` for continents, organizations and other domains. A country without a prominence value is also `"ranked"`. |
| `display` | `str | None` | The `to=`-rendered output string, or `canonical_name` when no `to=` was set. `None` on an output miss. |
| `highlight_ranges` | `list[tuple[int, int]]` | Unicode **code-point** offsets (not UTF-16), end-exclusive, into `display`. Empty for fuzzy matches, and when `display` does not hold the text because an alias matched. JS/browser callers must convert offsets. |
| `matched_name` | `str | None` | The stored name that the text matched, such as `"Holland"` for the Netherlands. `None` if it is not known. |

**Example**

```python
>>> from resolvekit import Resolver
>>> r = Resolver.lite()
>>> s = r.suggest("germany", top_k=1)[0]
>>> s.entity_id
'country/DEU'
>>> s.match_class
<MatchClass.EXACT_PREFIX: 'exact_prefix'>
>>> s.ranking_quality
'ranked'
>>> s.display
'Germany'
>>> s.highlight_ranges
[(0, 7)]
```

---

### `MatchClass` { #matchclass }

`StrEnum`. Reports how a [`SuggestionResult`](#suggestionresult) candidate was matched. Import it from `resolvekit.types`.

The four values, in ranking order (best first):

| Value | String | Meaning |
|---|---|---|
| `EXACT_PREFIX` | `"exact_prefix"` | The name starts with the query, or the query is the name with a code or a mark beside it. |
| `TOKEN_PREFIX` | `"token_prefix"` | A word/token inside the name starts with the query. |
| `INFIX` | `"infix"` | The query appears inside a word of the name. |
| `FUZZY` | `"fuzzy"` | A RapidFuzz near-match (typo tolerance). |

`suggest()` sorts by a lexicographic cascade: `(match_class, typed-punctuation match, whole-name match, typo_count, ended, -prominence, name-kind, name length, entity_id)`. So an exact prefix outranks a fuzzy match. When the query contains punctuation, names that hold it as typed come next. A state that no longer exists comes after the current places. Among ties, an entity whose complete name was typed (e.g. an acronym like `"EU"`) wins, unless it is a body of one country whose name or acronym `resolve()` does not read as that body, such as `"fin"`, then fewer typos, then more-prominent entities (where the tier is ranked). Three quarters of the prominence counts when the match is on a name other than the displayed one, so "arg" gives Argentina before Algeria ("Argelia" in Spanish). The whole prominence counts for `FUZZY` matches.

---

### `AugmentResult` { #augmentresult }

Returned by [`Resolver.augment(..., return_report=True)`](resolver.md#resolveraugment), and for each overlay by `Resolver.from_spec(..., return_report=True)`. [Bring your own data](../how-to/bring-your-own-data.md) shows how to use `augment`.

**Fields**

| Field | Type | Meaning |
|---|---|---|
| `resolver` | `Resolver` | The updated resolver with new attributes/codes attached. |
| `linked` | `int` | Rows that matched an existing entity and had their data merged in. |
| `minted` | `int` | Rows that matched no entity and were created as new entities (`on_miss="mint"`). |
| `skipped` | `int` | Rows that matched no entity and were dropped (`on_miss="skip"`). |
| `ambiguous` | `int` | Rows where the link key matched more than one entity. |
| `errors` | `list[str]` | One message for each skipped and ambiguous row, and for each code of a row that another entity has, or had before the row created a new one, such as `"record 2 (name='Atlantis'): No match for any link key"`. Rows are counted from 0. |

!!! warning "Heads up"
    `augment` requires a single-domain base. `link_on` accepts **code systems** (`iso3`, `dcid`,
    `wikidata`, …) and the `"name"` sentinel. Code-based linking is case-insensitive on the code
    value (the shared casefold normaliser applies, so `"FRA"`, `"fra"`, and `"Fra"` all link).
    Name-based linking (`link_on=["name"]`) requires at least one of `add_aliases` or `add_codes`
    to identify the name column.

**Example**

```python
from resolvekit import Resolver

base = Resolver.from_records(
    [{"id": "KE", "label": "Kenya", "iso3": "KEN"},
     {"id": "UG", "label": "Uganda", "iso3": "UGA"}],
    domain="custom", name="label", id="id", codes={"iso3": "iso3"},
)
report = base.augment(
    [{"iso3": "KEN", "pop_m": 55}],
    link_on=["iso3"],
    add_attrs=["pop_m"],
    on_miss="skip",
    return_report=True,
)
report.linked, report.minted, report.skipped, report.ambiguous   # 1, 0, 0, 0
report.resolver.entity("Kenya").attributes["pop_m"]              # 55
```

`Resolver.from_records` and `Resolver.augment` are methods on `Resolver`, not module-level functions. See [`from_records()`](resolver.md#resolverfrom_records) and [`augment()`](resolver.md#resolveraugment) for their parameters.

---

### `Capability` { #capability }

```python
from resolvekit.capabilities import Capability
```

The base class of matching that you add to a resolver. Write one or more of the methods below in a class of your own, and pass an instance in `capabilities`. [Write your own capability](../how-to/write-your-own-capability.md) has examples and the rules for combining answers.

| Method | Returns | Meaning |
|---|---|---|
| `match(question)` | [`Match`](#match), [`Reject`](#reject), [`Fail`](#fail) or `None` | Which entity the text names, for certain. Its answer passes every `min_tier`, `"exact"` too. |
| `search(question)` | A sequence of [`Candidate`](#candidate), `Fail` or `None` | Which entities the text may mean. Not asked in a call with `min_tier`. |
| `rerank(question)` | A score or `None` for each candidate, `Match`, `Reject`, `Fail` or `None` | The order of the candidates, highest score first, or which one is the answer. `None` in place of a score takes the candidate out. Not asked in a call with `min_tier`. See [Rerank candidates](../how-to/rerank-candidates.md). |
| `match_bulk(questions)`, `search_bulk(questions)`, `rerank_bulk(questions)` | A dictionary from questions to answers | The same for at most `batch_size` questions. A question left out counts as `None`. The default asks the single form about each question. |
| `open(catalogue)` | A context manager that yields a `Capability` | Entered once before the resolver is returned, and left when it closes. The object it yields answers the questions. Receives a [`Catalogue`](#catalogue). The default yields the object itself. |

| Class attribute | Type | Default | Meaning |
|---|---|---|---|
| `name` | `str` | The class name | Identifies the capability in results, profiles and saved files. |
| `version` | `str \| None` | `None` | Identifies the rules, model or data. `fingerprint()` and `snapshot()` need it. |
| `batch_size` | `int` | `256` | Most questions in one call of a `_bulk` method. |
| `candidate_limit` | `int` | `100` | Most inexact candidates that `rerank()` receives. Exact matches are not counted, and `rerank()` receives all of them. In each domain, `suggest()` reads at most 500 entities with a word that starts with the text, and the misspelt names among the 100 closest. Records added with `augment()` have their own 500. |
| `hint_keys` | `frozenset[str]` | `frozenset()` | The keys of `context={"hints": {...}}` that the class reads. |
| `overrides_stored` | `bool` | `False` | Whether answers from `match()` win over stored names and over other capabilities. Such a class is also asked about blocklisted texts and about codes given with `from_system=`. |

The fields of a dataclass are its settings. A recipe or a bundle stores them, so they must then hold values that JSON can store.

**Raises** Opening a resolver raises `TypeError` for a class without any of the methods, for a class that defines both forms of a method itself, such as `match()` and `match_bulk()`, and for an async method, and `ValueError` if the same capability is declared twice.

These codes appear in `ResolutionResult.reasons`:

| Reason | Status | Meaning |
|---|---|---|
| `capability_match` | `resolved` | `match()` named the entity. |
| `capability_suggestion` | `resolved` | `search()` accepted the entity, or `rerank()` chose it. |
| `capability_conflict` | `ambiguous` | An answer disagrees with a stored name, the built-in match or another answer. |
| `capability_unknown_entity` | `no_match` | The answer names an entity that is not in the loaded data, or not in the domain of its `ForDomain`. With `domain="org"`, an answer in `ForDomain("geo", ...)` that names a place counts as no opinion. In a file from `to_review()`, two names after the code mean that the ID now belongs to an entity without the name in the file. The candidates of such a row are what matching finds without the answer. |
| `capability_rejected` | `no_match` | `match()` or `rerank()` returned `Reject`, or `rerank()` took out the answer or every candidate. |
| `capability_failed` | `error` | A method raised an error, returned `Fail` or returned something invalid, such as a code system that is not loaded. |

---

### `Corrections` { #corrections }

```python
from resolvekit.capabilities import Corrections
```

A [`Capability`](#capability) that holds the answers a person has checked. Its answers win over stored names, over the built-in matching and over other capabilities, also for blocklisted texts and for codes given with `from_system=`. The filters of a call still apply. [How to reconcile a column with a review](../how-to/reconcile-a-column-with-review.md) has the steps.

| Member | Meaning |
|---|---|
| `Corrections(answers, *, strict=True)` | Takes a dictionary from each text to an entity ID, or to [`Reject(reason)`](#reject) for a text that names no entity. |
| `Corrections.from_csv(path, *, strict=True)` | Reads a file that [`BulkResult.to_review()`](#bulkresult) wrote and a person filled in. Raises `ValueError` for a file that it cannot follow, and names the row or the column. Warns with the number of rows that have a note or text in an added column but no choice. Files that `Crosswalk.to_csv()` wrote in earlier versions can be read too. |
| `.to_csv(path)` | Writes the answers to a file that `from_csv` reads. Answers from `from_csv` keep every column of their file, such as one for the reviewer. Rows without a choice are not written. A recipe or bundle does not keep the columns that `from_csv` ignores. |
| `.rows` | The answers, as dictionaries with the columns of the file. |
| `len(corrections)` | The number of answers. |

With `strict=True`, an ID that the loaded data does not have raises [`CorrectionsError`](#correctionserror) when the resolver opens. With `strict=False`, its text has no match. An ID that now belongs to an entity without the name in the file gives a warning when the resolver opens, and its answer still applies. Capitals, accents and punctuation do not count. A label in brackets, such as "(Kenya)", must still be a name of the country or parent, or the type.

`from_csv` reads these columns and ignores the others:

| Column | Meaning |
|---|---|
| `value` | The text. Required. |
| `chosen` | The entity ID, or `IGNORE` for a text that names no entity. Required. A row with an empty cell is skipped. |
| `note` | The reason, which `explain()` shows. |
| `cand_1_id`, `cand_1_name` and so on | The name that the chosen entity had when it was chosen. |
| `from_system` | The code system that the call must give. |
| `context.country`, `context.as_of`, `context.entity_types`, `context.parent_ids`, `context.attributes.<name>`, `context.hints.<name>` | What the context of the call must have. An empty cell asks for nothing. Separate several values with <code>&#124;</code>. |

A row applies to a call that has at least its context. The exact text goes before the same text with other capitals or spaces, that goes before a text that differs by a leading "the" or quotation marks around it, and then the row with the most context wins. A row also applies to its text with a full stop at the end, unless another row has that text. If two rows with as much context disagree about an exact text, the result is an `error` with the reason `capability_failed`. If they disagree about other spellings of the text, such as "Congo" and "congo" for "CONGO", neither applies, and `explain()` names them.

[`snap()`](#snap) and [`suggest()`](#suggest) do not use the answers.

```python
>>> from resolvekit.capabilities import Corrections, Reject
>>> corrections = Corrections({"Congo": "country/COG", "Atlantis": Reject("not a place")})
>>> resolver = rk.Resolver.auto(capabilities=[corrections])
>>> resolver.bulk(["Congo", "Atlantis", "France"], to="iso3")
['COG', None, 'FRA']
```

---

### `Question` { #question }

One text that a [`Capability`](#capability) is asked about. Import it from `resolvekit.capabilities`.

| Attribute | Type | Meaning |
|---|---|---|
| `text` | `str` | The text to match, as typed. |
| `context` | `ResolutionContext` | The filters and hints of the row, or of the call. Do not change it. |
| `domains` | `frozenset[str]` | The domains in which the answer counts. With `domain="org"`, or the type `"org"`, `geo` is one of them for its bodies with member countries, such as the UN. An answer that names a place then counts as no opinion. |
| `from_system` | `str \| None` | The code system given with `from_system=`. Only a class with `overrides_stored` is asked about such a text. |
| `candidates` | `tuple[CandidateSummary, ...]` | For `rerank()`: what was found, in the order of `ResolutionResult.candidates`. Empty for the other methods. |
| `answer` | `CandidateSummary \| None` | For `rerank()`: the candidate that is the answer so far. |
| `is_prefix` | `bool` | Whether the question comes from `suggest()`, where the text may be half typed. |
| `exact_matches` | `tuple[CandidateSummary, ...]` | The candidates that have the text as a full name or a code, ignoring case, accents and punctuation. |

---

### `CandidateSummary` { #candidatesummary }

An entity in `ResolutionResult.candidates` or `Question.candidates`. Import it from `resolvekit.types`.

| Attribute | Type | Meaning |
|---|---|---|
| `entity_id` | `str` | Its ID. |
| `canonical_name` | `str \| None` | Its main name. |
| `matched_name` | `str \| None` | The stored name that the text matched, or `canonical_name` if that is not known. Outside `suggest()`, it is usually in lower case. |
| `entity_type` | `str \| None` | Its type. |
| `match_tier` | `str \| None` | How it was found, as in [`ResolutionResult`](#resolutionresult). |
| `score` | `float \| None` | Its score, or `None` in `suggest()`. |
| `pack_id` | `str \| None` | Its domain. |
| `is_spelling_correction` | `bool` | Whether the text was read with its spelling corrected. |
| `entity` | `EntityRecord \| None` | The full record, read when you first use it. `None` in a result, where `Resolver.entity()` gives it. |

---

### `Match` { #match }

The entity that a text names, from `match()` or `rerank()`. In `rerank()`, set the `id` of a candidate. Import it from `resolvekit.capabilities`. All arguments are keyword-only. Set exactly one of `id`, `code` and `name`, or `ValueError` is raised.

| Field | Type | Meaning |
|---|---|---|
| `id` | `str \| None` | Full entity ID, e.g. `"country/KEN"`. |
| `code` | `tuple[str, str] \| None` | Code system and value, e.g. `("iso3", "KEN")`. If the system is not loaded, the text gets an `error` with the reason `capability_failed`. |
| `name` | `str \| None` | A stored name of the entity. `PreferTypes` and `prefer_types` settle a name that several entities share. |
| `reason` | `str` | Why, for the person who reads the result. `explain()` shows it. |

---

### `Candidate` { #candidate }

An entity that a text may mean, from `search()`. Import it from `resolvekit.capabilities`. It takes `id`, `code` or `name` as [`Match`](#match) does.

| Field | Type | Meaning |
|---|---|---|
| `score` | `float` | How well the entity fits, from 0 to 1. A value outside that range raises `ValueError`, so clip scores such as cosine similarity. A result shows at most 0.89. |
| `accept` | `bool` | Whether the entity can become the result. `False` (default) only lists it. |

---

### `Reject` { #reject }

`Reject(reason="")` says that a text names no entity, from `match()`, or that no candidate is the answer, from `rerank()`. Import it from `resolvekit.capabilities`. The result is `no_match` with the reason `capability_rejected`, also for a stored name or code. `result.explain()` shows the reason.

---

### `Fail` { #fail }

`Fail(reason)` says that one text could not be answered, for example because a model refused it. Import it from `resolvekit.capabilities`. The result is an `error` with the reason `capability_failed`.

---

### `Catalogue` { #catalogue }

The loaded records, as [`Capability.open()`](#capability) receives them. It covers the domains in which the capability counts, and can be used until the resolver closes. Import it from `resolvekit.capabilities` for type hints.

| Member | Returns | Meaning |
|---|---|---|
| `domains` | `frozenset[str]` | The domains in which the answers count. |
| `names()` | `Iterator[tuple[str, str]]` | Every stored name with its entity ID. |
| `entities()` | `Iterator[EntityRecord]` | Every record, with its types, codes and attributes. |
| `get(entity_ids)` | `Mapping[str, EntityRecord]` | The records with these IDs. An unknown ID is left out. |
| `allowed(question)` | `frozenset[str] \| None` | The IDs that pass the filters of the question and belong to the domains of the call, or `None` if every ID does. |
| `cache_dir(*depends_on)` | `Path` | A folder that keeps files between opens. It differs for each capability name and version, for each value in `depends_on`, and when the loaded data changes. |

---

### `CapabilityProfile` { #capabilityprofile }

Describes one capability of your own in a domain. `resolver.profile.for_domain(domain).custom` is a tuple of these.

| Field | Type | Meaning |
|---|---|---|
| `name` | `str` | Its name. |
| `version` | `str \| None` | Its version. |
| `methods` | `tuple[str, ...]` | Which of `match`, `search` and `rerank` it has. |
| `overrides_stored` | `bool` | Whether its answers win over stored names. |
| `batch_size` | `int` | Most questions in one call of a `_bulk` method. |
| `candidate_limit` | `int` | Most inexact candidates that `rerank()` receives. |
| `hint_keys` | `frozenset[str]` | The hints that it reads. |
| `settings` | `Mapping[str, object]` | Its fields. |
| `declaration` | `str` | Where it stands in `capabilities`. |

---

### `ResolverSettings` { #resolversettings }

The options a resolver was opened with that apply to all its domains. `resolver.profile.settings` is one of these.

| Field | Type | Meaning |
|---|---|---|
| `max_query_length` | `int` | Length at which a query is truncated. |
| `default_timeout` | `float \| None` | Time budget of a call without `timeout=`, in seconds. |
| `normalizer` | `NormalizationProfile \| str` | Normalization profile of a `TextNormalizer`, or the class name of a custom normalizer. Each domain also applies its own normalization. |
| `blocklist_size` | `int \| None` | Number of blocked forms. `0` means the blocklist is off, and `None` that a custom blocklist class decides what is blocked. |
| `default_blocklist` | `bool` | Whether the blocked forms are the default ones. |

---

### `SentinelBlocklist` { #sentinelblocklist }

```python
from resolvekit import SentinelBlocklist
```

Immutable set of normalized forms that the resolver rejects before running the pipeline. Your own entries also block a text with "the", a footnote mark at its end, or punctuation around it: `extra={"Chad"}` blocks `"(Chad)"`, `"Chad*"` and `"The Chad"`. An entry that is also a default one covers only the text itself. Blocked inputs return `NO_MATCH` with reason `"sentinel_blocked"`, unless a [`Capability`](#capability) with `overrides_stored` answers for them, or the text is one of the default ones and a record of your own has it as its name. `parse()` lists a blocked mention without such an answer in `dropped_spans` with the reason `sentinel`.

The default set covers common placeholders (`"unknown"`, `"n/a"`, `"<NA>"`, `"null"`, `"tbd"`, …), junk strings (`"qwerty"`, `"lorem"`, …), pure-punctuation sequences (`"---"`, `"..."`, …), and specific pure-digit strings (`"000"`, `"999"`).

```python
SentinelBlocklist(
    *,
    extra: frozenset[str] | set[str] | None = None,
    replace: frozenset[str] | set[str] | None = None,
)
```

| Parameter | Meaning |
|---|---|
| `extra` | Additional terms to block (merged with defaults). Normalized via casefold + strip. |
| `replace` | Replace the entire default set. When set, `extra` is ignored. |

**Methods**

| Method | Returns | Meaning |
|---|---|---|
| `.is_blocked(text)` | `bool` | Case-insensitive match of exactly this text against the blocked set. |
| `text in blocklist` | `bool` | Same as `.is_blocked(text)`. |

**Example**

```python
>>> bl = SentinelBlocklist()
>>> "unknown" in bl
True
>>> "Germany" in bl
False

>>> bl2 = SentinelBlocklist(extra={"myplaceholder"})
>>> "myplaceholder" in bl2
True
```

Pass a custom blocklist to `Resolver.auto(sentinel_blocklist=...)`, or disable blocking entirely with `Resolver.auto(sentinel_blocklist=None)`.

---

### `Report` { #report }

The results of `Dataset.evaluate()`, from `resolvekit.evals`. [Evaluation](../evaluation.md) shows how to use it.

| Field | Type | Meaning |
|---|---|---|
| `rows` | `tuple[Row, ...]` | One [`Row`](#row) for each case, in the order of the cases. |
| `metrics` | `Metrics` | Counts over all rows: `cases`, `correct`, `incorrect`, `indeterminate`, `errors`, `matched`, `matched_correct`, `false_assignments`, `false_abstentions` and `ambiguous`. `success` is `correct / cases`, and `matched_quality` is `matched_correct / matched`. |
| `parse_metrics`, `suggestion_metrics`, `calibration` | `ParseMetrics`, `SuggestMetrics`, `ProbabilityMetrics` | Measures of the parse cases, the suggest cases and the verified probabilities. |
| `capabilities` | `tuple[CapabilityUse, ...]` | For each capability of your own, its `name`, `calls`, `texts`, `reused` answers and `seconds`. |
| `resolver_id` | `str \| None` | Fingerprint of the resolver, or `None` if it could not be verified. |
| `provenance_issue` | `str \| None` | Why the resolver could not be verified. |
| `contract` | `Contract` | Digests of the cases, labels, tags, options and rules. Two reports can be compared if theirs agree. |
| `evaluator_versions` | `tuple[tuple[str, str], ...]` | Name and version of each custom evaluator. |
| `evidence_id` | `str \| None` | Digest of the whole report. It shows whether a saved report was changed. |
| `version` | `int` | Version of the file format. |

Methods: `assert_passed()`, `summary()`, `to_json(full=False)`, `to_pandas()` and `to_polars()`.

---

### `Row` { #row }

The expected and the observed result of one case.

| Field | Type | Meaning |
|---|---|---|
| `case_id` | `str \| int` | The `id` of the case. |
| `input` | `object` | The text or value of the case. |
| `expected` | label | The label, such as `Resolved` or `NoMatch`. |
| `observed` | `Observation` | What the resolver answered. See the table below. |
| `passed` | `bool \| None` | Whether the answer is right. `None` if it could not be checked. |
| `reason` | `str` | Why the row passed or not. |
| `issues` | `tuple[str, ...]` | What is missing to check the row. |
| `evaluators` | `tuple[EvaluatorObservation, ...]` | For each custom evaluator, its `name`, `version`, `result` and `error_detail`. |
| `tags` | `dict[str, Scalar]` | The tags of the case. |
| `supplied_context` | `dict[str, object] \| None` | The context of the case. |

The fields that end in `_evidence` hold the saved form of the case.

`row.observed` has these fields:

| Field | Type | Meaning |
|---|---|---|
| `status` | `Status` | `resolved`, `ambiguous`, `no_match`, `invalid_input`, `blocked`, `error`, `parsed` or `suggested`. |
| `identity` | `Resolved \| None` | The entity, with `pack_id` and `entity_id`. |
| `candidates` | `tuple[Resolved, ...]` | The candidates of a lookup. |
| `candidate_order` | `str \| None` | `ranked`, `unranked` or `interleaved`. |
| `candidates_complete` | `bool` | Whether no candidate was cut off. |
| `score` | `float \| None` | The score of the match. |
| `verified_probability` | `float \| None` | The probability of a match, if it was validated. |
| `spans` | `tuple[SpanObservation, ...]` | The mentions of a parse case, with `start`, `end`, `status` and `identity`. |
| `suggestions` | `tuple[SuggestionObservation, ...]` | The entries of a suggest case, with `identity`, `ranking_quality` and `match_class`. |
| `reasons` | `tuple[str, ...]` | The [reason codes](#resolutionresult) of the result. |
| `effective_context` | `dict[str, object] \| None` | The context that was applied. |
| `projection` | `object` | The output for the `to` of the case. |
| `projection_issue` | `str \| None` | Why there is no such output. |
| `pack_failures` | `tuple[tuple[str, tuple[str, ...]], ...]` | The domains that failed, each with its reasons. |
| `error_detail` | `str \| None` | The error of the case. |
| `capabilities` | `tuple[str, ...]` | Your own capabilities that answered or failed. |

---

### Other classes { #other-classes }

These classes are parts of the results and settings above. Import them for annotations.

| `resolvekit.types` | Meaning |
|---|---|
| `CandidateEvidenceSummary` | One item of `CandidateSummary.top_evidence`: the source, field and value that matched. |
| `CandidateScorecard` | One candidate of a `Scorecard`, in `winner` and `alternatives`. |
| `PipelineTiming` | `Scorecard.timing`: `total_ms`. |
| `InspectMatch` | One match of an `InspectionReport`, from [`diagnostics.inspect()`](resolver.md#diagnostics). |
| `MatchTier` | Enum of the kinds of match, with the values of [`match_tier`](#resolutionresult). |
| `NormalizedText` | A text in `original` and `normalized` form, as `TextNormalizer` returns it. |
| `SQLiteTuning` | `pool_size`, `cache_size_mb` and `mmap_size_mb` of the [`sqlite_tuning` option](resolver.md#shared-options). |
| `TraceSink` | Base class of a receiver for the [`trace` option](resolver.md#shared-options). Write `emit(event)` in a subclass. |
| `LoggingTraceSink` | A `TraceSink` that writes each event to a Python logger. Takes `logger_name`, `level` and `output_format`, which is `"text"` or `"json"`. |
| `TraceEvent` | One event, with `event_type`, `source`, `data` and `timestamp`. |
| `EventType` | Enum of the kinds of event, such as `constraint_applied` and `decided`. |

| `resolvekit.capabilities` | Meaning |
|---|---|
| `ExactMatching`, `FullTextSearch`, `FuzzyMatching`, `DefaultMatching` | [Declarations of the built-in matching](../how-to/configure-matching.md). They take no arguments. |
| `ResolverProfile` | `resolver.profile`: a `DomainProfile` for each domain in `domains`, the `settings`, and a `Feature` for parsing, code lookup, suggestions and custom capabilities. |
| `DomainProfile` | The matching of one domain: whether codes, parts of names and misspelt names match, its code systems and the preferred types. |
| `Feature` | Whether a feature is `supported`, available with the loaded data (`availability`) and `enabled`, with a `reason`. |

| `resolvekit.specs` | Meaning |
|---|---|
| `EntityType` | One entity type for every row of a `RecordSource`. |
| `Overlay` | A table that a recipe [adds to its data](../how-to/rebuild-a-resolver.md), with the options of [`augment()`](resolver.md#resolveraugment). |

---

## Errors { #errors }

All public errors are importable from `resolvekit` or the dedicated `resolvekit.errors` namespace. The errors most callers need:

```python
from resolvekit import (
    ResolverError,
    ResolutionError,
    AmbiguousResolutionError,
    EntityNotFoundError,
    GroupNotFoundError,
    CorrectionsError,
    DataPackNotAvailableError,
    DownloadError,
    ExplainNotAvailableError,
    NoModulesInstalledError,
    OutputMissingError,
    ResolutionTimeoutError,
    ResolverClosedError,
    UnknownCodeSystemError,
    UnknownContextKeyError,
    UnknownDomainError,
    UnknownOutputError,
)
```

All of the above are also available via `resolvekit.errors`. The full catalogue of datapack and registry errors (e.g. `DataPackRuntimeVersionError`, `ModuleConflictError`) lives exclusively in `resolvekit.errors`.

### `ResolverError` { #resolvererror }

Base class for all resolvekit errors. Carries an optional `.hint` attribute (a `str | None`) surfaced as a PEP 678 `__notes__` entry — it appears in tracebacks automatically.

`except ResolverError` also catches every data pack error (`DataPackError` and its subclasses) and the errors of `resolvekit.evals`. Errors keep their message, hint and attributes when they are pickled, for example between `multiprocessing` workers, or copied.

### Error codes { #error-codes }

Each public error class has a `code`, a string that does not change with the message. Use it in logs or API responses.

```python
try:
    rk.resolve("Germany", to="ISO3")
except ResolverError as e:
    print(e.code)  # unknown_output
```

A subclass that does not set its own `code` has its parent's.

| Class in `resolvekit.errors` | `code` |
|---|---|
| `ResolverError` | `resolver_error` |
| `AmbiguousGroupError` | `ambiguous_group` |
| `AmbiguousLinkError` | `ambiguous_link` |
| `AmbiguousResolutionError` | `ambiguous_resolution` |
| `BundleError` | `bundle_error` |
| `CorrectionsError` | `corrections_error` |
| `DataModuleNotFoundError` | `data_module_not_found` |
| `DataPackError` | `datapack_error` |
| `DataPackNormalizerVersionError` | `datapack_normalizer_version` |
| `DataPackNotAvailableError` | `datapack_not_available` |
| `DataPackRuntimeVersionError` | `datapack_runtime_version` |
| `DownloadError` | `download_failed` |
| `EntityNotFoundError` | `entity_not_found` |
| `EnvironmentVariableError` | `environment_variable` |
| `ExplainNotAvailableError` | `explain_not_available` |
| `FingerprintError` | `fingerprint_error` |
| `GroupCoverageError` | `group_coverage` |
| `GroupNotFoundError` | `group_not_found` |
| `IncompatibleFeatureSchemaError` | `incompatible_feature_schema` |
| `IncompatibleVersionError` | `incompatible_version` |
| `InvalidKeyError` | `invalid_key` |
| `LinkError` | `link_error` |
| `CapabilityBindingError` | `capability_binding` |
| `MissingModuleDependencyError` | `missing_module_dependency` |
| `ModuleConflictError` | `module_conflict` |
| `ModuleRegistryError` | `module_registry_error` |
| `NoModulesInstalledError` | `no_modules_installed` |
| `OutputMissingError` | `output_missing` |
| `OverlayConstraintError` | `overlay_constraint` |
| `RecordsError` | `invalid_records` |
| `RegistryError` | `registry_error` |
| `ResolutionError` | `resolution_error` |
| `ResolutionTimeoutError` | `resolution_timeout` |
| `ResolverClosedError` | `resolver_closed` |
| `UnknownCodeSystemError` | `unknown_code_system` |
| `UnknownContextKeyError` | `unknown_context_key` |
| `UnknownDomainError` | `unknown_domain` |
| `UnknownGroupSourceError` | `unknown_group_source` |
| `UnknownOutputError` | `unknown_output` |
| `UnsupportedStoreError` | `unsupported_store` |

| Class in `resolvekit.evals` | `code` |
|---|---|
| `EvaluationError` | `evaluation_error` |
| `IncompleteEvidenceError` | `incomplete_evidence` |
| `QualityError` | `quality_failure` |

`BuildExecutionError` in `resolvekit.builder.pipeline` has the code `build_execution_error`.

### `ResolutionError(ResolverError)` { #resolutionerror }

A resolution attempt did not produce a usable result. `.iso2`, `.iso3`, `.name` and `.flag` of a [`ResolutionResult`](#resolutionresult) also raise it when they cannot read the entity of a resolved result. `.status` is then `RESOLVED`.

| Attribute | Type | Meaning |
|---|---|---|
| `.status` | `ResolutionStatus` | The status that triggered the error. |
| `.candidates` | `list[CandidateSummary]` | Available candidates (may be empty). |

When data cannot be read, `.__cause__` is the original exception, such as a `sqlite3.DatabaseError`.

### `ResolutionTimeoutError(ResolutionError, TimeoutError)` { #resolutiontimeouterror }

Raised when a call runs out of the time that `timeout` or `default_timeout` gives it. A call that returns a [`ResolutionResult`](#resolutionresult) does not raise it: the result has the status `error` and the reason `timeout`. If a method of a [capability](../how-to/write-your-own-capability.md) was running when the time ran out, `hint` names it and the seconds that it took. For `bulk()`, that is in the log.

### `ResolverClosedError(ResolverError, RuntimeError)` { #resolverclosederror }

Raised when a resolver, store, snapshot or catalogue is used after it was closed.

### `DownloadError(DataPackError)` { #downloaderror }

Raised when a download fails for any reason: a file cannot be fetched, it arrives corrupt, or the cache directory is not writable. `.__cause__` is the original exception. When downloads are off, missing data raises `DataPackNotAvailableError` instead.

| Attribute | Type | Meaning |
|---|---|---|
| `.module_id` | `str` | The module whose data was requested. |
| `.url` | `str \| None` | The address of the file that failed, without a user name or password. `None` when no single file is at fault, for example when the cache directory is not writable. |

### `EnvironmentVariableError(ResolverError, ValueError)` { #environmentvariableerror }

Raised when `RESOLVEKIT_OFFLINE` or `RESOLVEKIT_AUTO_DOWNLOAD` has a value that resolvekit does not accept. Import it from `resolvekit.errors`.

| Attribute | Type | Meaning |
|---|---|---|
| `.variable` | `str` | The name of the variable. |
| `.value` | `str` | The value that was read. |
| `.accepted` | `tuple[str, ...]` | The accepted values. |

### `AmbiguousResolutionError(ResolutionError)` { #ambiguousresolutionerror }

Raised by `resolve_id()` (default `on_ambiguous="raise"`) when multiple entities match.

| Attribute | Type | Meaning |
|---|---|---|
| `.candidates` | `list[CandidateSummary]` | The ambiguous candidates. |

**Example**

```python
from resolvekit import AmbiguousResolutionError

try:
    rk.resolve_id("Congo")
except AmbiguousResolutionError as e:
    entity_ids = [c.entity_id for c in e.candidates]
    # ['country/COD', 'country/COG']
```

### `GroupNotFoundError(ResolutionError)` { #groupnotfounderror }

Raised by [`group()`](#group) and [`groups()`](#groups) when no group has the name or ID. `.suggestions` holds the nearest names. When another publisher has the name, `.sources` lists the publishers that have it.

### `AmbiguousGroupError(ValueError, ResolverError)` { #ambiguousgrouperror }

Raised by [`group()`](#group) when several groups have the name and none is the default.

| Attribute | Type | Meaning |
|---|---|---|
| `.calls` | `tuple[str, ...]` | The call that opens each group. |

### `GroupCoverageError(ValueError, ResolverError)` { #groupcoverageerror }

Raised by [`group()`](#group), [`groups()`](#groups), [`group_of()`](#group-of), `within()` and lookups with a group in `parent_ids` when `as_of` is before the first date of every matching list. `.history_from` is the first date that works. For a list that is known only in its current edition, the message says so.

### `ResolvekitWarning(UserWarning)` { #resolvekitwarning }

The base class of every warning that resolvekit issues at run time. Filter on it to silence or raise all of them:

```python
import warnings

warnings.simplefilter("ignore", rk.ResolvekitWarning)
```

### `GroupTermsWarning(ResolvekitWarning)` { #grouptermswarning }

Issued by [`group()`](#group), [`group_of()`](#group-of), `within()`, and `resolve`, `bulk`, `parse` and `snap` with such a group in `parent_ids`, when the source of a list is `restricted` or `unstated`. Each call gives it once, and `groups()` does not. The message names each list and its terms, and [`Group.reuse`](#group-class) has them too.

```python
import warnings

warnings.simplefilter("ignore", rk.GroupTermsWarning)   # silence it
warnings.simplefilter("error", rk.GroupTermsWarning)    # raise it
```

### `UnknownGroupSourceError(ValueError, ResolverError)` { #unknowngroupsourceerror }

Raised by [`group()`](#group) and [`groups()`](#groups) when `source=` matches no publisher or list. `.available` lists the publishers to choose from.

### `EntityNotFoundError(ResolutionError)` { #entitynotfounderror }

Raised by `Resolver.related()` and `Resolver.diagnostics.unresolved_relations()` when the string `entity_or_id` argument matches no entity.

```python
import resolvekit as rk
from resolvekit import EntityNotFoundError

try:
    rk.default().related("NoSuchPlaceXYZ")
except EntityNotFoundError as e:
    print(e)
```

### `RecordsError(ValueError, ResolverError)` { #recordserror }

Raised by `Resolver.from_records()`, `Resolver.augment()` and recipes with records when a table has records that cannot be used. The message counts the problems of each kind and gives the first records.

```python
from resolvekit.errors import RecordsError
```

| Attribute | Type | Meaning |
|---|---|---|
| `.problems` | `tuple[RecordProblem, ...]` | Every problem found, in record order. |
| `.table` | `str | None` | Name of the recipe input, or `None` outside a recipe. |

A `RecordProblem`, from `resolvekit.types`, has a `row` counted from 0, a `column` or `None`, a `message`, and a `code`. For `repeated_id`, `same_as` is the row that holds the ID already, and for `conflicting_values` the first row that links to the same entity:

| `code` | Meaning |
|---|---|
| `missing_id` | The ID column has no value. Only recipes require one. |
| `repeated_id` | An earlier record that can be used has the same ID. In `augment()`, it also has a name, code, attribute or dates that would be lost. |
| `empty_name` | No name column has a value. |
| `invalid_value` | A cell holds a value that its column cannot store, such as a list in a code column or an infinite number, a date column holds something that is no day, `valid_until` is not after `valid_from`, a row is not a dict, or a CSV row has more filled cells than the header. |
| `not_found`, `ambiguous`, `invalid_key` | With `on_miss="error"`, `augment()` found no entity, several, or no usable link key. |
| `id_in_use` | `augment()` would create an entity with the ID of a loaded one. |
| `conflicting_values` | In `augment()`, an earlier row that links to the same loaded entity has another value for a code or an attribute. |

Values are checked before anything is linked, so `augment()` reports `invalid_value` first and the last five codes once every value is valid. A recipe reports `missing_id` before all others, except for rows that cannot be read.

### `UnknownOutputError(ValueError, ResolverError)` { #unknownoutputerror }

Raised when `to=`, `rk.to()` or `Resolver.to()` names a code system or attribute that nothing loaded has, or a language that no loaded name has, as in `"name:ko"`, or has a malformed `name:` token. In a list with another output, such as `["name:ko", "name"]`, such a language counts as no value. Every call checks the name before it looks anything up, against all the loaded data, whatever its `domain=`. A column that your records declare is known even when all its cells are empty. `related()`, `within()` and [`Group`](#group-class) methods also raise it for `"aliases"`, which is a list.

```python
from resolvekit import UnknownOutputError  # or: from resolvekit.errors import UnknownOutputError
```

| Attribute | Type | Meaning |
|---|---|---|
| `.token` | `str` | The unrecognised token. |
| `.available` | `list[str]` | All the names that `to=` accepts, or an empty list when the name is known but does not fit. |

The message gives the names that the unknown one could stand for: `"ISO3"` and `"alpha3"` suggest `iso3`. Without one, it lists all names. For a locale such as `"name:fr-FR"`, `.hint` gives the token to use, `name:fr`, and for a language it lists those of the loaded names.

### `UnknownCodeSystemError(ValueError, ResolverError)` { #unknowncodesystemerror }

Raised when `from_system=` names a code system that no loaded pack carries, and when `EntityRecord.to(system)` names a code system or attribute that the entity lacks. An unknown name in `to=` raises [`UnknownOutputError`](#unknownoutputerror).

```python
from resolvekit import UnknownCodeSystemError  # or: from resolvekit.errors import UnknownCodeSystemError
```

| Attribute | Type | Meaning |
|---|---|---|
| `.system` | `str` | The requested code system name. |
| `.available` | `list[str]` | Code system, attribute and pivot names available in the relevant scope. |

The message gives the names that the unknown one could stand for, or lists all code systems. If a bundled module that is not loaded has the system, `.hint` names the module, such as `org.channels` for `from_system="oecd:channel"`.

### `OutputMissingError(ResolverError)` { #outputmissingerror }

Raised at runtime when a resolved entity (and the full fallback chain) has no value for the requested output, under `on_no_value="raise"` (or `on_no_value="auto"` for scalar `resolve()`/`snap()`).

```python
from resolvekit import OutputMissingError  # or: from resolvekit.errors import OutputMissingError
```

| Attribute | Type | Meaning |
|---|---|---|
| `.entity_id` | `str` | The entity that was resolved but lacked the output. |
| `.requested` | `str` | The output token that was requested (last in the fallback chain). |
| `.available_codes` | `list[str]` | Code systems the entity does carry. |

Carries `.hint` listing the available codes.

### `UnknownContextKeyError(ValueError, ResolverError)` { #unknowncontextkeyerror }

*Added in v0.1.3.*

Raised when a `context=` dict contains a key that is not a valid `ResolutionContext` field, when `hints` has a key that no [capability](#capability) declares, or when none of the searched domains can apply a key.

```python
from resolvekit.errors import UnknownContextKeyError
```

| Attribute | Type | Meaning |
|---|---|---|
| `.unknown` | `list[str]` | The keys that the call cannot use. |
| `.valid` | `list[str]` | The keys that it can use. |
| `.domains` | `list[str] | None` | The searched domains if none of them can apply the keys. `None` if the keys do not exist. |

Carries `.hint` listing the valid keys.

**Example**

```python
try:
    rk.resolve("Germany", context={"region": "Europe"})
except UnknownContextKeyError as e:
    print(e.unknown)   # ['region']
    print(e.valid)     # ['as_of', 'attributes', 'country', 'entity_types', 'hints', 'parent_ids']
```

---

### `CorrectionsError(ValueError, ResolverError)` { #correctionserror }

Raised when a resolver opens with [`Corrections`](#corrections) that name entity IDs the loaded data does not have. In `ForDomain`, only the records of that domain count, and the UN, the EU and NATO are records of `geo`. If another domain has the ID, the hint names that domain. The message gives the file and the first ten rows, with the entity that a text names by its code or its exact name, and `offenders` lists every ID.

| Attribute | Type | Meaning |
|---|---|---|
| `.offenders` | `list[str]` | The unknown entity IDs. |

Correct the IDs, or pass `strict=False` to `Corrections`.

---

## Next { #next }

**[Resolver class reference](resolver.md)** — constructors (`auto`, `lite`, `from_modules`), concurrency notes, and the full method list including `within`, `diagnostics`, and context-manager protocol.

**[Convert between code systems](../how-to/convert-between-code-systems.md)** — end-to-end patterns for `from_system` / `to` pivots and bulk column normalization.
