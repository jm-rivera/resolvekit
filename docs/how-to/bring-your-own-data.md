# How to bring your own data

Resolve against your own entities and attach external data to an existing resolver —
using `Resolver.from_records` and `Resolver.augment`.

Use [a recipe with named inputs](rebuild-a-resolver.md#rebind-named-tables) when you need to save the build settings and rebind tables. Named inputs check all declared columns and IDs. `Resolver.from_records()` and `augment()` raise `ValueError` when the data lacks a column that you name. A row with a blank `id` in `from_records()` gives a `ResolvekitWarning` and gets a number as its ID. The numbers count only the rows without an ID.

To search your records and the bundled countries or organizations with one resolver, [list both in a recipe](rebuild-a-resolver.md#combine-sources).

## Resolve against your own records

`Resolver.from_records` mints one entity per row and hands you a fully operational
resolver over your data. No database, no server, no schema up front.

The resolved entity ID follows the pattern `<domain>/<id>`:

```
'custom/w1'
'custom/w1'
```

```python
from resolvekit import Resolver

r = Resolver.from_records(
    [{"id": "w1", "label": "Widget", "sku": "abc"},
     {"id": "w2", "label": "Gadget", "sku": "xyz"}],
    domain="custom",     # the default
    name="label",        # required: which column is the canonical name
    id="id",             # entity-ID seed column (sequential ints if omitted)
    codes=["sku"],       # code columns (list → system name == column name)
)
r.resolve("Widget").entity_id      # 'custom/w1'
r.entity("abc", from_system="sku").entity_id      # 'custom/w1'
```

### Name the domain

`domain` names the kind of thing your records describe. Use letters, digits, `-` and `_`, and start with a letter or a digit. Results show the name as `pack_id`, and `domain=`, `ForDomain` and `profile.for_domain()` accept it. It is also the default entity-ID prefix and entity type.

```
currency
currency/NVC
```

```python
with Resolver.from_records(
    [{"code": "NVC", "title": "Novarian crown"}],
    name="title", id="code", domain="currency",
) as currencies:
    result = currencies.resolve("Novarian crown", domain="currency")
    print(result.pack_id)
    print(result.entity_id)
```

`"geo"` and `"org"` use the matching rules for places and organizations. Every other name uses the same generic rules as `"custom"`, so a misspelt `"orgs"` gets those too.

With `"org"`, misspelt names are corrected, and the result has `is_spelling_correction=True`:

```
org/S1
True
```

```python
with Resolver.from_records(
    [{"id": "S1", "supplier": "Horizon Logistics"}],
    name="supplier", id="id", domain="org",
) as suppliers:
    result = suppliers.resolve("Horizonn Logistics")
    print(result.entity_id)
    print(result.is_spelling_correction)
```

A text that is one or two letters from a record can also be the name of something that
your data does not have. Pass `min_tier="exact"` to refuse corrections.

The generic rules correct misspelt names in data with up to 25,000 names. If another
record has a similar name, they correct one wrong letter: "Hope Communiy Initiative" is
"Hope Community Initiative" beside "Hope Women Initiative". The result is ambiguous with
two wrong letters, and if each word is in one of your names: "Red Skirt" can be a third
article beside "Red Shirt" and "Blue Skirt". With `"geo"`, a misspelt name is found only
if its first four letters are right.

### Text with more words than the name

A text that names a town, country, branch or status after the name of a record is no match,
because it could be another place or organization. The reason is `partial_name`, and the
record is the first candidate:

```
no_match
custom/F1
custom/F1
```

```python
with Resolver.from_records(
    [{"id": "F1", "facility": "Kenyatta National Hospital", "other": ["KNH Nairobi"]}],
    name="facility", id="id", aliases="other",
) as facilities:
    result = facilities.resolve("Kenyatta National Hospital, Nairobi")
    print(result.status)
    print(result.candidates[0].entity_id)
    print(facilities.resolve_id("KNH Nairobi"))
```

Numbers, legal forms such as "Ltd", and words such as "the" and "group" do not count as more words, so
`"Kenyatta National Hospital Ltd"` matches. A number has
[a rule of its own](../explanation/how-resolution-works.md#decision). To match such texts:

- If your data has the town or status in the text of the name, move it to a column of its own before you call `bulk()`.
- If a few longer forms come back often, list them in the `aliases` column.
- For the rest, write the column to a [review file](reconcile-a-column-with-review.md) with `to_review()`, and copy `cand_1_id` to `chosen` in the rows where the first candidate is right.

### Column mapping

| Kwarg | What it does | Required? |
|---|---|---|
| `name` | Column whose value becomes the canonical name | Yes |
| `id` | Column to use as the entity-ID seed; sequential ints if omitted. Give it if you save IDs, because a new or moved row changes the numbers | No |
| `codes` | List of column names to expose as code systems, or a `{"system": "column"}` dict | No |
| `aliases` | Column or list of columns holding extra resolvable aliases | No |
| `attrs` | Columns to attach as attributes; `"rest"` keeps all unlisted columns (default drops them). [Filter by them](refine-resolution-with-context.md#filter-by-attributes) with `context={"attributes": {column: value}}`, also for a column of countries | No |
| `entity_type` | Column name to read the type from each row, or a literal string to stamp on every entity. Defaults to `domain`, also for a row with a blank cell in the column. A blank string raises `ValueError` | No |
| `valid_from` | Column of the first day on which a record is valid. See [Records with dates](#records-with-dates) | No |
| `valid_until` | Column of the first day on which a record is no longer valid | No |
| `domain` | Name of the domain; `custom` if omitted | No |
| `namespace` | Override the entity-ID prefix (defaults to `domain`) | No |

Attribute columns accept finite scalar values. Date and time values are stored
as ISO-formatted strings. `Decimal` values are stored as floats, so supply text
to keep more than about 15 significant digits. Encode a list or object as text before supplying it
as an attribute.

The name of an attribute column does not change how names match. A column called
`prominence` or `country_code` is stored like any other, and `to=` returns your value.
The fields `EntityRecord.prominence` and `EntityRecord.country_code` come only from
resolvekit's own data.

Standalone builds reserve explicit IDs before assigning sequential IDs. For
example, if any row supplies ID `0`, the first row without an ID receives `1`.

### Records with dates

`valid_from` and `valid_until` name the columns with the dates of each record. A lookup
with `as_of` in its context then finds only the records that are valid on that day.
`valid_until` is the first day on which a record is no longer valid. Here one ministry
ends on 31 December 2018 and another starts on 1 January 2019, so both cells hold
`2019-01-01`:

```
custom/M1
custom/M2
ambiguous
2019-01-01
```

```python
with Resolver.from_records(
    [{"id": "M1", "ministry": "Ministry of Trade", "start": None, "end": "2019-01-01"},
     {"id": "M2", "ministry": "Ministry of Trade", "start": "2019-01-01", "end": None}],
    name="ministry", id="id", valid_from="start", valid_until="end",
) as ministries:
    print(ministries.resolve_id("Ministry of Trade", context={"as_of": "2018-12-31"}))
    print(ministries.resolve_id("Ministry of Trade", context={"as_of": "2019-01-01"}))
    print(ministries.resolve("Ministry of Trade").status)
    print(ministries.entity("custom/M2").valid_from)
```

A name or code that only records outside their dates have is no match, and never a similar
record. The reason is `filtered_by_constraint`, `result.candidates` lists the records first, and
`result.explain()` gives their dates.

Without `as_of` the dates have no effect. For a table with a date in each row, pass the
column to `bulk()`, as in `context={"as_of": df["date"]}`. A row without a date gets no
date filter, and a warning counts such rows.

A cell takes a `date`, a `datetime`, a `numpy.datetime64` or an ISO string, as `as_of`
does. Spaces around the text do not count. A blank cell is no limit. A year, a month, other text, or a `valid_until` that is
not after `valid_from` is listed in `RecordsError`. If no record of a domain with the
generic rules has a date, `as_of` raises
[`UnknownContextKeyError`](../reference/api.md#unknowncontextkeyerror) there.

### Records that cannot be used

`from_records` raises [`RecordsError`](../reference/api.md#recordserror) if a
record has no name, repeats an ID, or has a value that its column cannot store, such
as a dict in a name column or a list in an attribute column. The error lists every
such record. Once you correct a record, its ID counts again, so a later record with
that ID can be reported next. CSV rows with more filled cells than the header are
reported before all others, because their values are in the wrong columns. Rows are counted from 0, as in a list or
`DataFrame.iloc`:

```python
from resolvekit.errors import RecordsError

rows = [
    {"id": "C1", "name": "Aster Marine"},
    {"id": "C2", "name": ""},
    {"id": "C1", "name": "Birch Freight"},
]
try:
    Resolver.from_records(rows, name="name", id="id")
except RecordsError as error:
    [(p.row, p.column, p.code) for p in error.problems]
    # [(1, 'name', 'empty_name'), (2, 'id', 'repeated_id')]
```

The message counts the problems of each kind, and gives the first records:

```text
RecordsError: 202 problems in the records:
  164 empty names in 'supplier': records 238, 340, 502, 511, 640, ...
  37 repeated IDs in 'supplier_id': records 1011 (same as 1010), 1034 (same as 1012), 1090 (same as 1089), 1127 (same as 1012), 1203 (same as 1188), ... Record 1011: ID 'S-88' is already used by record 1010
  record 161: attribute column 'rating' must contain a finite scalar value, got float
```

To load a table without these records, drop them. Of the records with one ID, this
keeps the first that can be used:

```python
import pandas as pd

df = pd.DataFrame(rows)
try:
    suppliers = Resolver.from_records(df, name="name", id="id")
except RecordsError as error:
    bad = {p.row for p in error.problems}
    good = df.iloc[[row for row in range(len(df)) if row not in bad]]
    suppliers = Resolver.from_records(good, name="name", id="id")
```

A name in a dropped record can then match another entity, so check what you drop.

To give one entity several names, such as one for each language, put a list in the
alias column of one record:

```python
rows = [{"id": "C1", "name": "Aster Marine", "other": ["Aster Maritime", "Áster"]}]
Resolver.from_records(rows, name="name", id="id", aliases="other")
```

**`codes` — list vs dict form.** Pass a list when the column name is also the system
name you want to query by:

```python
codes=["sku"]           # r.entity("abc", from_system="sku")
```

Pass a dict to map an external system name onto a different column:

```python
codes={"iso3": "country_code"}   # r.entity("KEN", from_system="iso3")
```

!!! note
    Code lookup via `entity()` is case-insensitive: `"ABC"` and `"abc"` both
    match. Store code values in whatever case your data
    uses; resolvekit casefolds on lookup.

**Names that `to=` already uses.** Your `flag` and `numeric` columns come first. The
built-in ones are worked out from the ISO codes, and apply only where no loaded data
has a code or attribute of that name. If one table has a `flag` column,
`to="flag"` gives your value for every entity that has one and nothing for the others.
`entity.flag` is still the emoji.

`name`, `aliases` and every name that starts with `name:` always read the names of the
entity. A column with one of these names raises `ValueError` when you list it in
`codes` or `attrs`. So does a code called `continent` or `numeric`, and an attribute
called `iso2` or `iso3`. The error lists every such column with what to do about it.
An attribute is also refused if it has the name of a code that is read from another
column, as with `codes={"sku": "new_sku"}` and `attrs=["sku"]`, because `to="sku"`
returns the code. Give a code system another name, or rename the attribute column in
the data:

```python
codes={"my_name": "name"}   # r.resolve("Kenya", to="my_name")
```

Declare a `numeric` column as an attribute. If it holds ISO 3166-1 numbers, you can
also declare it as the code `iso_numeric`. Any other number under that name would
replace the ISO number of the country.

With `attrs="rest"` such columns are loaded with one warning. Read them from
`entity.attributes`.

**Empty columns.** A column that you list in `codes` or `attrs`, or that
`attrs="rest"` picks up, is an output even when all its cells are empty, so
`to="website"` gives no value for each row and no error. A listed column that is
not in the data raises `ValueError`. A table without rows has no columns to check
or to pick up.

### Accepted data forms

`data` (the first positional argument) accepts any of:

- `list[dict]` — one dict per row
- `dict` — mapping of id → record dict
- A file path (string or `Path`) to a CSV, JSON, or JSONL file
- A `pandas.DataFrame` (requires `resolvekit[pandas]`)
- A `polars.DataFrame` (requires `resolvekit[polars]`)

A CSV row with more filled cells than the header raises `RecordsError`. Put quotation
marks around a value that holds the separator. Semicolons or tabs can separate the columns
instead, as in a file that Excel saves where the comma is the decimal mark. The file must
be UTF-8.

With `attrs="rest"`, a column whose name is a number, such as a year in a dataframe,
becomes an attribute with the number as text, so `to="2020"` reads it. A recipe takes
only columns with text names.

## Attach external data to an existing resolver

`augment` links rows from an external dataset onto a resolver's existing entities,
attaching new codes, aliases, or attributes without rebuilding the resolver.

This example joins per-country GDP figures onto the bundled country entities by ISO-3
code. The base is a single-domain geo resolver (`Resolver.lite()`); rows are matched on
`iso3`, and unmatched rows (here `"ZZZ"`) are skipped:

```
linked=2 minted=0 skipped=1 ambiguous=0
113.4
```

```python
from resolvekit import Resolver

base = Resolver.lite()   # single-domain geo resolver

report = base.augment(
    [{"iso3": "KEN", "gdp_usd_bn": 113.4},
     {"iso3": "UGA", "gdp_usd_bn": 49.3},
     {"iso3": "ZZZ", "gdp_usd_bn": 0.0}],   # ZZZ matches nothing -> skipped
    link_on=["iso3"],      # ordered code systems (or "name") to match on
    add_attrs=["gdp_usd_bn"],  # columns to attach to linked entities
    on_miss="skip",        # "skip" (default) | "mint" | "error"
    return_report=True,    # return AugmentResult; omit to get the resolver directly
)
report.linked, report.minted, report.skipped   # (2, 0, 1)
report.resolver.entity("Kenya").attributes["gdp_usd_bn"]   # 113.4
```

An attribute is also an output. An entity without it follows the same
[`on_no_value` rule](convert-between-code-systems.md#fall-back-when-a-code-is-missing)
as one without a code:

```python
r = report.resolver
r.resolve("Kenya", to="gdp_usd_bn")               # 113.4
r.bulk(["Kenya", "France"], to="gdp_usd_bn")      # [113.4, None]
```

A list in `to=` and views from `r.to()` return text, here `"113.4"`.

Matching is case-insensitive on code values, so `"KEN"`, `"ken"`, and `"Ken"` all link
to the same entity.

### Augment parameters

| Kwarg | What it does |
|---|---|
| `link_on` | Ordered code systems or `"name"` for an exact match against stored names and aliases |
| `columns` | `{"role_or_system": "column"}` mapping for lookup systems, the name field, and explicit ID seeds |
| `add_codes` | Code columns to write, as a list or a `{"system": "column"}` dict |
| `add_aliases` | Alias columns. Each cell can contain one alias or a list of aliases |
| `add_attrs` | Columns to attach as attributes on matched entities |
| `valid_from`, `valid_until` | Columns with the [dates](#records-with-dates) of new entities. A row that links to a loaded entity does not change its dates |
| `on_miss` | What to do when a row doesn't match: `"skip"` (default), `"mint"` (create a new entity), or `"error"` |
| `return_report` | If `True`, returns an `AugmentResult` instead of the resolver directly |

`AugmentResult` fields: `resolver`, `linked`, `minted`, `skipped`, `ambiguous`, `errors`.

`errors` has one message for each skipped and ambiguous row, and one for each code that a row gives its entity and that another entity has, or had before the row created a new one. It gives the position of the row, counted from 0, the values that `link_on` looks up, and the reason:

```
record 1 (name='Atlantis'): No match for any link key
record 2 (name='Congo'): Multiple entities match: country/COD, country/COG
```

```python
report = Resolver.lite().augment(
    [{"name": "Kenya", "desk": "Nairobi"},
     {"name": "Atlantis", "desk": "Lisbon"},
     {"name": "Congo", "desk": "Kinshasa"}],
    link_on=["name"],
    add_attrs=["desk"],
    return_report=True,
)
print("\n".join(report.errors))
```

If the loaded data corrects misspelt names, those that `augment` added are corrected too.

`augment` warns when no row links or becomes a new entity, when the table has no column for an entry in `link_on`, or when it leaves out a row that `on_miss` does not ask to leave out. These are ambiguous rows, rows with another code than the entity of their name, and rows without a usable key with `on_miss="mint"`. The warning gives the row counts and one such row. An empty table does not warn. A missing column raises `ValueError` if it is named in `add_codes`, `add_aliases`, `add_attrs`, `valid_from` or `valid_until`, or if `columns` maps the name, the ID, or an entry of `link_on`, `add_codes` or `add_aliases` to it. `columns` does not apply to `add_attrs`, `valid_from` and `valid_until`, which name their columns themselves. A code or attribute that a [built-in output](#column-mapping) would hide also raises `ValueError`.

The BYOD build cache checks the contents of source datapacks and verifies the
saved build report before reuse. An unchanged copy of a source pack can reuse
the same build. Resolver subclasses and custom lookup backends use private
augmentation builds because their lookup rules can differ from the stored data.
A pack class of your own with other storage rules than the built-in pack of its
domain is also built each time.
If a cached entry is incomplete, the error identifies its directory. Pass
`cache=False` to build a fresh pack while leaving that entry available for
inspection. If the cache directory cannot be written, `from_records()` and
`augment()` raise `OSError`. Pass `cache=False`, or set `RESOLVEKIT_CACHE_DIR` to a
writable directory. Keep SQLite source packs finalized before loading
them. Finish writes, checkpoint the WAL if used, and close the writer.

For `link_on=["name"]`, use a `name` field or map another column with
`columns={"name": "product_name"}`. The mapped column takes priority when
populated. Name-only input also works for an attribute update or a link
report without `add_codes` or `add_aliases`. A legacy row with no name can
link by its sole supplied alias. A
populated name that misses does not fall back to its alias. Linking preserves
the target's visible canonical name and type. Repeated links combine aliases
and attributes. The entity then shows the codes in `add_codes` and the attributes in
`add_attrs` of a linked row in place of its own. Its old codes still find it, until
another entity gets one of them. An empty cell replaces nothing.

A row does not link by an old code alone, because its publisher may have given the code to
another record. The row counts as unmatched. With `on_miss="mint"` it creates a new entity,
with a warning that names the entity that had the code. To link late rows that still have
the old code, add a key that confirms it, as in `link_on=["sku", "name"]`.

`augment` warns when a row gives its entity a code that another entity has. Both keep the
code, and a look-up of it is ambiguous. Correct the row, or use `add_attrs` for a value that
several entities share.

With an ID column, which `on_miss="mint"` or `columns={"id": ...}` reads, `augment` also warns when a code links a row to an
entity with another ID and another name. The row may be a new record with a reused or
mistyped code, and its attributes have replaced those of the entity. Correct the code and
run it again. If the record changed its name and its ID, no change is needed.

Rows for one entity must agree: `augment` raises
[`RecordsError`](../reference/api.md#recordserror) if a code or an attribute of one
row would be lost. For a table with one row for each country and year, keep one year or
give each year its own column first. Rows that create one entity, because they have the
same ID, must also agree on the name and the dates. A row without dates takes those of
the others.

`link_on` is tried in order. With `link_on=["sku", "name"]`, a row whose `sku` no entity
has links by name only to an entity without a `sku`. An entity with the same name and
another `sku` is another record, so the row counts as unmatched and `on_miss` applies.
To link by name whatever the codes are, use `link_on=["name"]`.

A name links a row only to an entity that is valid on some day on which the row is
valid. A clinic that opens on the day on which another one with its name closed is a new
record. With `on_miss="skip"`, the errors of the report name the entity whose dates do not
overlap. A code links whatever the dates are, so a record can change its name and keep its
code.

The dates of a row apply only if it creates an entity. If it links to a loaded entity,
that entity keeps its own dates, and `augment` warns with the number of such rows. The
name and codes that the row adds have no dates of their own.

Use `columns={"sku": "previous_sku"}` with `link_on=["sku"]` and
`add_codes={"sku": "new_sku"}` to match on one column and add a code from
another. A linked row writes only requested enrichments. A minted row also
keeps its supplied lookup codes, with an explicit output value taking precedence
for the same system. When several rows create one entity, an output value in any of
them takes precedence over all their lookup codes. A code added by one augmentation is available to later
augmentations.

With `on_miss="mint"`, a row can create an entity after a usable key was checked
and no match was found. The row needs a name or a sole supplied alias for its
label. Ambiguity stops key evaluation. Rows without a usable key are skipped. A key that stands in for a missing name, such as a list in a code
column, raises `RecordsError` if it cannot be stored. Use `on_miss="error"` to raise
[`RecordsError`](../reference/api.md#recordserror) with every unlinked row. The
report counts linked, minted, skipped, and ambiguous input rows once each.
Selected attribute values are validated before linking, even for rows that
would otherwise be skipped. Encode a list or object as text before supplying
it as an attribute.

Supply numeric IDs, names, and codes as text when the spelling matters. For
example, numeric `4.0` is read and written as `"4"`. Literal `"4.0"` stays distinct.
Older packs may contain `"4.0"` for a numeric source column. Link to those
packs using the stored string, or rebuild the base and its dependent layers
from the source rows. Check matches before using `on_miss="mint"` to avoid
creating duplicates.

Use `columns={"id": "stable_id"}` or keyed record input to keep a minted ID
across changed source rows. An explicit mint cannot claim a visible or sibling
entity ID. Generated IDs stay stable for the same rows, options, and parents within a
build identity version. Use explicit ID seeds to preserve minted IDs when
rebuilding an older layer across versions.
Within one `augment()` call, new rows that repeat an explicit ID refer to one
entity, so use distinct IDs for distinct records.

!!! warning "Heads up"
    `augment` requires a **single-domain** base resolver — pass `Resolver.lite()`,
    `Resolver.auto(domains=["geo"])`, or a `from_records` base, not a multi-domain
    `Resolver.auto()`. `link_on` accepts **code systems** (`iso3`, `dcid`, `wikidata`, …) and
    the `"name"` sentinel. Code values match case-insensitively. ISO numeric
    keys accept both `"004"` and `"4"` for the same code unless they match
    different entities.

## Reopen or migrate saved overlays

Save the base and overlay paths in load order. Reopen with
`Resolver.from_datapacks(datapack_paths=[base_path, *overlay_paths], ...)` and
pass the runtime options you need, such as `capabilities` and `default_timeout`.
An overlay built with earlier layers present requires that complete ordered
prefix. Independent overlays on the same base can be combined when their
creation claims do not conflict.

A legacy BYOD overlay can still be read and is reported as unverified. To
migrate, keep the old files and reader available. Point `RESOLVEKIT_CACHE_DIR`
at a separate directory and load the original verified base paths. Run
`augment` with the original rows and mappings, from the oldest layer to the
newest. Supply each old minted ID's seed explicitly when continuity is needed.
Compare resolved IDs and exported values between the original and rebuilt
catalogues before changing the paths in production. Leave a layer on the
previous compatible runtime if its input rows are missing or an identity
conflict cannot be resolved. To roll back, stop new writes and restore the old
reader together with its original pack paths.

## Next

- [Resolver reference](../reference/resolver.md) — full parameter listings for
  `from_records` and `augment`.
- [API reference](../reference/api.md) — module-level functions and the `AugmentResult`
  type.
