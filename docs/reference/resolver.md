# `Resolver`

`Resolver` is the main class in resolvekit. It owns the loaded data packs and exposes every resolution method. The module-level convenience functions (`rk.resolve`, `rk.bulk`, etc.) use the [active resolver](api.md#default). Use `Resolver` directly when you need lifecycle control, isolated configuration, or multiple resolvers with different module sets.

```python
from resolvekit import Resolver
```

## Constructors

The four data-loading constructors share a common set of tuning options described in [Shared options](#shared-options) below.

---

### `Resolver.auto()`

Loads every installed module whose data ships with its package, across all domains (`geo` and `org` by default). This includes modules of other packages. Downloaded modules and `org.channels` load only when you name them in [`from_modules()`](#resolverfrom_modulesmodule_ids), so two machines with the same packages give the same answers.

```python
r = Resolver.auto()
r.domains  # ['geo', 'org']
```

Pass `domains=` to restrict by domain:

```python
r = Resolver.auto(domains=["geo"])
r.domains  # ['geo']
```

Like bare `Resolver.auto()`, the `domains=` form leaves out the remote tiers (the admin and cities packs), downloaded or not. `domains=["org"]` loads the `org` modules only, without the UN, the EU and other bodies with member countries. To have these too, name `geo.continental_unions` and the `org` modules in `from_modules()`. For a fixed country-level geo resolver with the smallest footprint, use [`Resolver.lite()`](#resolverlite) instead.

---

### `Resolver.lite()`

Loads only the four country-level geo modules: `geo.countries`, `geo.regions`, `geo.continents`, `geo.continental_unions`. Skips the larger admin-tier and cities dictionaries.

```python
r = Resolver.lite()
r.domains  # ['geo']
```

Use this when startup time or resident memory matters and country-level resolution is sufficient. The SymSpell fuzzy index still builds lazily on the first fuzzy query, so exact-name and code resolution carries no additional overhead.

To extend the lite set with admin-1 coverage:

```python
r = Resolver.lite(module_ids=["geo.countries", "geo.admin1"])
```

!!! note
    `geo.admin1` is a remote module (~12 MB). Call `rk.download("geo.admin1")` first on a fresh install.

---

### `Resolver.from_modules(module_ids=)`

Loads a specific list of installed modules.

```python
# country/DEU   0.95
r = Resolver.from_modules(module_ids=["geo.countries"])
result = r.resolve("Germany")
result.entity_id   # "country/DEU"
result.score  # 0.9521...
result.status      # <ResolutionStatus.RESOLVED: 'resolved'>
```

This is how [downloaded modules](api.md#download) are loaded:

```python
import resolvekit as rk

rk.download("geo.cities")
r = Resolver.from_modules(module_ids=["geo.countries", "geo.cities"])
```

Pass `module_ids=None` to load the same modules as `auto()`.

---

### `Resolver.from_datapacks(datapack_paths=)`

Loads modules from explicit filesystem paths instead of installed packages. Intended for custom or development builds.

```python
r = Resolver.from_datapacks(datapack_paths=["/data/custom-geo-pack"])
```

Each path must point to a directory containing a `metadata.json` file.

A domain other than `geo` and `org` uses the matching rules of `custom`, unless a pack is registered for it. To leave out a domain, leave out its paths.

---

### `Resolver.from_spec()`

Pass a `ResolverSpec` or mapping to select data and configure matching. Validate a JSON recipe before opening the resolver.

```python
from pathlib import Path

from resolvekit import Resolver, ResolverSpec

spec = ResolverSpec.model_validate_json(Path("resolver.json").read_bytes())
resolver = Resolver.from_spec(spec)
print(resolver.resolve_id("Germany"))
resolver.close()
```

`sources` lists the data, and one resolver holds all of it. The classes are in `resolvekit.specs`.

| Source | Data |
| --- | --- |
| `Modules()` | The modules that `auto()` loads. |
| `Modules(["geo.countries", "geo.regions"])` | Installed modules by ID, as in `from_modules()`. One ID can be a string. |
| `Datapacks(["packs/projects"])` | Datapack directories. Relative paths start from the working directory. |
| `RecordSource("projects", name="title", ...)` | A table that you pass in `inputs={"projects": ...}`, with the options of [`from_records()`](../how-to/bring-your-own-data.md#column-mapping), such as `valid_from` and `valid_until` for the [dates of the records](../how-to/bring-your-own-data.md#records-with-dates). |

Sources can share a domain. Each `RecordSource` needs an input name and a namespace of its own. A source that has an entity ID of another source in its domain raises `ModuleConflictError`. The modules load first, and the other sources follow in the order given.

A recipe without overlays opens through `from_datapacks()`. A subclass that overrides `auto()`, `lite()`, `from_modules()` or `from_records()` does not change how it opens. A recipe with overlays raises `ValueError` if the subclass overrides `from_datapacks()` or `augment()`.

Put serializable settings in the spec. Pass a custom `trace` sink, `normalizer` or `sqlite_tuning` to `Resolver.from_spec()` in Python. `sentinel_blocklist` in the spec takes a `SentinelBlocklist` or `None`, and the same argument to `Resolver.from_spec()` replaces it.

`inputs` binds each named table. A recipe stores the name, version and settings of a [capability](api.md#capability) of your own, so pass its class with `capability_types=[...]`. Opening raises `CapabilityBindingError`, also a `ValueError`, if a class is missing, does not accept the saved settings, or has another `version`, `hint_keys`, `candidate_limit` or `overrides_stored`. Other classes in `capability_types` are ignored. `return_report=True` returns a dictionary with an [`AugmentResult`](api.md#augmentresult) for each overlay, and each one holds the opened resolver.

See [Rebuild a resolver from a recipe](../how-to/rebuild-a-resolver.md) for versioned JSON, several sources, and ordered overlays.

---

### `Resolver.from_records(data, *, domain="custom", namespace=None, name, id=None, aliases=None, codes=None, attrs=None, entity_type=None, valid_from=None, valid_until=None, cache=True, warm=True, capabilities=UNSET, **resolver_kwargs)` { #resolverfrom_records }

Builds a resolver from a table of your own. Each row becomes one entity with the ID `<namespace>/<id>`. [How to bring your own data](../how-to/bring-your-own-data.md) has the steps.

**Parameters**

- **`data`**: A list of dicts, a dict from ID to record, the path of a CSV, JSON or JSONL file, or a pandas or Polars DataFrame. Required.
- **`domain`** (`str`, default: `"custom"`): Name of the domain. `"geo"` and `"org"` use the matching rules of those domains, and any other name the generic rules.
- **`namespace`** (`str | None`, default: `None`): Prefix of the entity IDs. `None` uses `domain`.
- **`name`** (`str | list[str]`): Column of the canonical name, or a list of columns. Required.
- **`id`** (`str | None`, default: `None`): Column of the IDs. With `None`, the keys of a dict are the IDs, and other records are numbered in order.
- **`aliases`** (`str | list[str] | None`, default: `None`): Columns of other names. A cell can hold a list.
- **`codes`** (`list[str] | dict[str, str] | None`, default: `None`): Columns of codes. A list uses the column names as code systems. A dict maps each system to its column.
- **`attrs`** (`list[str] | "rest" | None`, default: `None`): Columns to keep as attributes. `"rest"` keeps every column that no other argument names. `None` leaves these columns out.
- **`entity_type`** (`str | Column | EntityType | None`, default: `None`): Column of the types, or one type for every row. `None` uses `domain`.
- **`valid_from`**, **`valid_until`** (`str | None`, default: `None`): Columns of the first day on which a record is valid, and of the first day on which it no longer is. Lookups with `as_of` use them.
- **`cache`** (`bool`, default: `True`): Keep the built data on disk, and use it again for the same input.
- **`warm`**, **`capabilities`** and `**resolver_kwargs`: The [shared options](#shared-options).

**Returns** a `Resolver`.

**Raises**

- **`RecordsError`**: When a record has no name, a repeated ID, a value that cannot be stored, or dates in the wrong order. The error lists all of them.
- **`ValueError`**: When the data lacks a column that an argument names, `domain` or `namespace` has a character that is not allowed, or a code or attribute has the name of a built-in output.

**Example**

```python
from resolvekit import Resolver

r = Resolver.from_records(
    [{"id": "w1", "label": "Widget", "sku": "abc"},
     {"id": "w2", "label": "Gadget", "sku": "xyz"}],
    name="label", id="id", codes=["sku"],
)
r.resolve_id("Widget")          # "custom/w1"
r.resolve("Gadget", to="sku")   # "xyz"
```

---

### Resolver inspection and replay

| Method or property | Purpose |
| --- | --- |
| `resolver.capabilities` | Frozen matching declarations. |
| `resolver.profile` | Effective matching, decision, and availability details. `resolver.profile.settings` is a [`ResolverSettings`](api.md#resolversettings) with the timeout and input options. |
| `resolver.variant(capabilities=...)` | Independently open the same catalogue with a replacement capability selection. |
| `resolver.fingerprint()` | Verify and identify the effective catalogue and plan. A capability of your own needs a `version`. |
| `resolver.snapshot()` | Retain verified data and options for independent opens or export. |
| `Resolver.from_bundle(path, *, strict=False, capability_types=())` | Open an exported snapshot bundle, which must stay in place for later calls of `fingerprint()`, `snapshot()`, `augment()` and `variant()`. `strict=True` refuses a different runtime. `capability_types` supplies the classes of your own capabilities. |

See [Configure matching](../how-to/configure-matching.md) and [Deploy a verified resolver](../how-to/deploy-a-resolver.md).

---

## Shared options

The four data-loading constructors accept these keyword arguments. With `from_spec()`, put serializable settings in the spec and pass runtime objects separately.

| Option | Type | Default | Description |
|---|---|---|---|
| `cache_size` | `int` | `1024` | LRU result cache entries. `0` disables the cache. |
| `capabilities` | `Sequence[Capability]` | Pack defaults | Select matching and decision behavior. See [Configure matching](../how-to/configure-matching.md). |
| `default_timeout` | `float | None` | `None` | Default per-call timeout in seconds. `None` means no limit. Zero, negative, infinite and NaN values raise `ValueError` when the resolver is built. `bulk()` applies it to each row, and `snap()` to each candidate label. `entity()`, `parse()` and `parse_bulk()` do not use it. |
| `sentinel_blocklist` | `SentinelBlocklist | None` | `DEFAULT_BLOCKLIST` | Junk-input blocklist. `None` disables it. |
| `max_query_length` | `int` | `1000` | Longer inputs are cut to this number of characters. |
| `normalizer` | `TextNormalizer | None` | `None` | Text transform of your own, which runs before the normalization of each pack. |
| `sqlite_tuning` | `SQLiteTuning | None` | `None` | Connections and memory for each data file. `None` uses `SQLiteTuning(pool_size=2, cache_size_mb=8, mmap_size_mb=128)`. |
| `trace` | `bool | TraceSink` | `False` | A [`TraceSink`](api.md#other-classes) that receives the events of the matching pipeline. To read the events, pass a sink of your own or `LoggingTraceSink()`. |
| `warm` | `bool` | `True` | Start a background daemon thread during construction that pre-builds all lazily-constructed indexes (the SymSpell typo index and the lists of accented place and organization names). `False` keeps construction fully lazy; the index builds on the first query that reaches the fuzzy tier. See [`Resolver.warm()`](#resolverwarm). |

!!! info "Threads and the cache"
    Several threads can share one `Resolver`. The query cache preserves case, whitespace, context, domain and any explicit input system. Raw and projected outputs reuse a decision. A request for an entity attaches a record after that lookup. A timed call can reuse a stored decision, and stores its own only if it finishes in time. Detailed diagnostics and queries longer than `max_query_length` bypass the decision cache. Errors and unranked exact-code collisions are never stored.

**Threshold** — `resolver.profile` shows the score from which each pack accepts a match. A `NO_MATCH` result caused by a score below the threshold still carries `result.score` equal to the top candidate's calibrated score. This lets you distinguish a near-miss (`score=0.66`) from a true no-candidate (`score=None`).

**`sentinel_blocklist`** — Inputs like `"unknown"`, `"n/a"`, and `"null"` return `NO_MATCH` without running the pipeline. Only a record of your own with one of the default texts as its name, or a [`Capability`](api.md#capability) with `overrides_stored`, can answer for them. Extend the defaults:

```python
from resolvekit import SentinelBlocklist

blocklist = SentinelBlocklist(extra={"tbd", "missing"})
r = Resolver.auto(sentinel_blocklist=blocklist)
```

Disable entirely with `sentinel_blocklist=None`.

Recipes, bundles and `fingerprint()` include the blocklist.

---

## Lifecycle

`Resolver` supports the context manager protocol. Use it when you want guaranteed cleanup.

```python
with Resolver.from_modules(module_ids=["geo.countries"]) as r:
    entity_id = r.resolve_id("Nigeria")  # "country/NGA"
# r is closed here
```

`close()` releases the underlying SQLite stores. It's idempotent — calling it twice is safe. Calling `resolve()` after `close()` raises `ResolverClosedError`. A call that another thread has started finishes, or raises the same error if it has to wait for a database connection.

---

## Methods

### `resolve(text, *, to=None, domain=None, context=None, from_system=None, include_entity=False, timeout=None, min_tier=None, prefer_types=UNSET)`

Resolves a single string.

**Parameters**

- **`text`** (`str | int | float | None`) — The text or code to resolve. `None` is a text without a match. Required.
- **`to`** (`str | list[str] | type[EntityRecord] | None`, default: `None`) — Controls the return type. `None` returns a `ResolutionResult`. A code system name (`"iso3"`, `"dcid"`) returns that code string. An attribute name (`"flag"`, `"name"`, or one from your own data) returns that attribute in its stored type. A `flag` or `numeric` column in the loaded data takes the place of the built-in one. `EntityRecord` returns the full entity object. A list such as `["iso3", "name"]` is a fallback chain: the first value the entity has is returned as text, and the chain takes the same names as [`to()`](#resolver-to).
- **`domain`** (`str | list[str] | None`, default: `None`) — Search only this domain (`"geo"`) or list of domains. `"org"` includes the [bodies with member countries](../explanation/entities-and-modules.md#org-organizational-entities), such as the UN, whose records are in `geo`. It takes precedence over the domains that `entity_types` implies. A domain that is not loaded raises `UnknownDomainError`, and an empty list raises `ValueError`. Leave it out to search every domain. The same holds for every query method that takes `domain`.
- **`context`** (`ResolutionContext | dict | None`, default: `None`) — Resolution hints. Accepts a [`ResolutionContext`](api.md#resolutioncontext) or a plain `dict` with shorthand keys (`country`, `entity_types`, `parent_ids`, `attributes`, `as_of`). Unknown dict keys, and keys that none of the searched domains can apply, raise `UnknownContextKeyError`. `parent_ids` takes the ID or the name of a group or region, by the [rule of `within()`](#what-the-name-of-a-region-means). An entity type or parent ID that nothing loaded can match, or a country code that no loaded country has, raises a `ResolvekitWarning`. When `as_of` is set, acts as a hard point-in-time filter: entities outside their `[valid_from, valid_until)` window are dropped, and a closed organization found by exact name or explicit code is replaced by its recorded successor.
- **`from_system`** (`str | None`, default: `None`) — Treat the input as a code in this system. Accepts any system known to the loaded packs (`code_systems()` lists them); common ones are `"iso2"`, `"iso3"`, `"iso_numeric"`, `"dcid"`, `"wikidata"`. An unknown system raises `UnknownCodeSystemError`. Skips name resolution.
- **`include_entity`** (`bool`, default: `False`) — Populate `result.entity` with the full `EntityRecord`. Without it, `result.iso2`, `.iso3`, `.name` and `.flag` read the entity when you use them, so the resolver must still be open. It has no effect with `to=`. Note: the module-level `rk.resolve()` defaults this to `True` for notebook ergonomics; `Resolver.resolve()` defaults to `False`.
- **`timeout`** (`float | None`, default: `None`) — Per-call limit in seconds. Overrides `default_timeout`. Must be positive if set. The deadline is cooperative. A blocking store operation, including a wait for a SQLite connection, can delay the timeout response.
- **`min_tier`** (`"exact" | "acronym" | "fts" | None`, default: `None`) — Weakest kind of match to accept. `"exact"` accepts codes and names, including aliases. `"acronym"` adds acronym matches and `"fts"` adds full-text matches. Fuzzy matches, spelling corrections and [suggestions](api.md#capability) never qualify, even when a weaker full-text match supports them. A national agency's abbreviation of up to three letters, such as `"KFW"`, counts as a name only when `country` or `parent_ids` gives its donor. Weaker candidates are dropped, and an input with none left returns no match with the reason `below_min_tier`. Any other value raises `ValueError`.
- **`prefer_types`** (`str | Collection[str] | None`, default: `UNSET`) — Entity type, or a collection of them, that breaks a tie, such as `"org.institution"`. An ambiguous result resolves when exactly one entity that carries the query as a code or name has one of these types or a subtype. A misspelt name counts only when the spelling correction alone gives one entity and the corrected name is ambiguous. A type that no loaded module has does nothing and raises a `ResolvekitWarning`. Other results do not change. When omitted, the resolver's [`PreferTypes`](../how-to/configure-matching.md#prefer-an-entity-type) capability applies. `None` leaves ties unbroken.

**Returns**

- `to=None` → `ResolutionResult`.
- `to="iso3"` (or any scalar code/attribute) → `str | None`.
- `to=EntityRecord` → `EntityRecord | None`.
- `to=[...]` → `str | None`.

With `to=`, no match gives `None`.

**Warns** — With `to=`, a `ResolvekitWarning` names the entity when the text was read by correcting its spelling. Without `to=`, read `is_spelling_correction` of the result.

**Raises**

- **`AmbiguousResolutionError`** — When `to=` is set and the result is ambiguous, and without `to=` when several entities have the code in `from_system=` and `prefer_types=` does not choose one.
- **`OutputMissingError`** — When the entity has no value for `to=`, or for any name in a `to=` list. For `None` instead, use [`to(..., on_no_value="null")`](#resolver-to).
- **`ResolutionError`** — When an output was requested and the lookup failed. Exceeding `timeout` raises its subclass `ResolutionTimeoutError`. With `to=None` the result has status `error` instead.
- **`UnknownOutputError`** — When nothing loaded has a code system or attribute named in `to=`. The name is checked before the lookup.
- **`ValueError`** — When `timeout <= 0`, or when `min_tier` is not a known tier.
- **`ResolverClosedError`** — When the resolver has been closed.

!!! note
    `resolve_id()` and `require_id()` always return the entity ID string.

---

### `to(output, *, on_no_value="auto")` { #resolver-to }

```python
r.to(
    output: str | list[str],
    *,
    on_no_value: Literal["auto", "null", "raise"] = "auto",
) -> OutputView
```

Return an `OutputView` bound to `output`. All resolution calls through the view apply the output spec automatically.

**Parameters**

- **`output`** (`str | list[str]`) — Target code system, attribute or name variant (e.g. `"iso3"`, `["iso3", "name"]`, `"name:fr"`). The name grammar accepts `name`, `name:<lang>`, `name:<kind>`, and optionally `name:<kind>:<script>`. `<kind>` ∈ {`canonical`, `alias`, `endonym`, `exonym`, `acronym`} (`abbr` is accepted as an alias for `acronym`). Kind tokens resolve only for packs that carry the corresponding name kind; the bundled packs provide canonical names, per-language names (`en`, `fr`, `es`, `de`, `ru`, `ja`, `it`, `pt`, `zh`, `ar`, `sw`), and aliases. For a country, `name:<lang>` in a language other than English is its CLDR name. Former countries have no CLDR name, so they give another stored name or none. Required.
- **`on_no_value`** (`"auto" | "null" | "raise"`, default: `"auto"`) — What to do with a match that has no value for the output. `"auto"` = raise `OutputMissingError` for scalar, and `"warn"` for bulk; `"raise"` = always raise; `"null"` = always return `None`.

**Returns** — `OutputView`.

**Raises**

- **`UnknownOutputError`** — When `output` contains a malformed token or names an unknown code system or attribute.

**Example**

```python
from resolvekit import Resolver

r = Resolver.from_modules(module_ids=["geo.countries"])
iso3 = r.to("iso3")

iso3.resolve("France")           # → "FRA"
iso3.resolve_id("France")        # → "country/FRA"  (entity ID, not pivoted)
iso3.bulk(["France", "Germany"])  # → ["FRA", "DEU"]
iso3.snap(query="Tanzanya", candidates=["country/TZA", "country/ZMB"])  # → "TZA"
```

See also [`OutputView`](api.md#outputview) for the full method list.

---

### `resolve_id(text, *, on_ambiguous="raise", from_system=None, domain=None, context=None, timeout=None, min_tier=None, prefer_types=UNSET)`

Resolves text and returns the entity ID string, or `None`.

**Parameters**

- **`text`** (`str`) — Text to resolve. Required.
- **`on_ambiguous`** (`"raise" | "null" | "best"`, default: `"raise"`) — Controls what happens when the input matches multiple entities. `"raise"` raises `AmbiguousResolutionError`. `"null"` returns `None`. `"best"` returns the top candidate's entity ID, or `None` if [no candidate can be the best](../how-to/handle-ambiguous-matches.md#best-take-the-top-candidate).
- **`from_system`** (`str | None`, default: `None`) — Force code-system lookup. Same semantics as `resolve()`.
- **`domain`**, **`context`**, **`timeout`**, **`min_tier`**, **`prefer_types`** — Same as `resolve()`. Both rules apply before `on_ambiguous`.

**Returns** — Entity ID string (`"country/DEU"`), or `None` on no match or ambiguity (`on_ambiguous="null"`).

**Warns** — A `ResolvekitWarning` names the entity when the text was read by correcting its spelling.

**Raises**

- **`AmbiguousResolutionError`** — When `on_ambiguous="raise"` and the input is ambiguous. The exception carries `.candidates`.
- **`ResolutionError`** — When the pipeline errored.

**Example**

```python
# "country/KOR"   "country/COD"   None
r.resolve_id("South Korea")
r.resolve_id("Congo", on_ambiguous="best")
r.resolve_id("Congo", on_ambiguous="null")
```

---

### `require_id(text, *, domain=None, context=None)`

Like `resolve_id()`, but raises instead of returning `None`. The resolver's `PreferTypes` capability applies.

**Returns** — Entity ID string. Guaranteed non-None.

**Warns** — A `ResolvekitWarning` names the entity when the text was read by correcting its spelling.

**Raises**

- **`AmbiguousResolutionError`** — When resolution is ambiguous.
- **`ResolutionError`** — For any non-resolved result (no match, error).
- **`ResolverClosedError`** — When the resolver has been closed.

Use this when a missing match should be treated as a pipeline error rather than handled inline.

---

### `bulk(values, *, to=None, domain=None, context=None, from_system=None, on_no_match="warn", on_ambiguous="warn", on_no_value="warn", on_error="raise", fill_value=None, min_tier=None, prefer_types=UNSET, timeout=None)`

Resolves a collection of values. With `to=`, one `ResolvekitWarning` counts the rows without a value by cause, and names the texts that were read by correcting the spelling. In each policy, `"warn"` gives `None` and counts the row, and `"null"` gives `None` without counting it. In a pandas column of text, `None` is NaN, or `pandas.NA` before pandas 3. Empty inputs, and texts that [`Corrections`](api.md#corrections) ignores, are never counted.

**Parameters**

- **`values`** — Input collection: `pd.Series`, `pl.Series`, `numpy.ndarray`, `list`, or `tuple`. Required.
- **`to`** — Output of each row. `None` (default) returns a `BulkResult`. A scalar code or attribute name returns the native shape directly, and so does a list of names, which is a fallback chain.
- **`domain`** — Optional domain filter.
- **`context`** (`ResolutionContext | dict | None`) — Resolution hints, broadcast to every row. Dict shorthand keys: `country` (ISO alpha-2/alpha-3 or a country name), `entity_types`, `parent_ids`, `attributes`, `as_of`, `hints`. A dict value that is a `pd.Series`, `pl.Series` or NumPy array has one value for each row, by position. If it is a `pd.Series` with another index than the values, it raises `ValueError`. A column can also be a value inside `attributes` or `hints`. A list is one value for every row, and raises `ValueError` for a key that takes one value. In a column of `entity_types` or `parent_ids`, a cell is one text or a list. A blank text or a missing value in a column gives its row no value for that key. The context of a row whose own text is blank is not read. A text in a `country` column that names no country, or several, raises `ValueError` with the position of the first such row, or follows `on_error`. Each distinct parent and entity type is checked once for a call. A parent name that several groups share raises `AmbiguousGroupError` in any row, whatever `on_error` is, and a parent or type that nothing loaded has gives a `ResolvekitWarning`. Unknown keys, and keys that none of the searched domains can apply, raise `UnknownContextKeyError`, whatever `on_error` is.
- **`from_system`** — Force code-system interpretation for all inputs.
- **`on_no_match`** (`"warn" | "null" | "raise"`, default: `"warn"`) — A row without a match. `"raise"` raises `ResolutionError`.
- **`on_ambiguous`** (`"warn" | "null" | "raise" | "best"`, default: `"warn"`) — A row that could mean several entities. `"raise"` raises `AmbiguousResolutionError`. `"best"` takes the top candidate, gives no value if [no candidate can be the best](../how-to/handle-ambiguous-matches.md#best-take-the-top-candidate), and raises for an unranked exact-code tie. `BulkResult.source` retains the raw ambiguity for review.
- **`on_no_value`** (`"warn" | "null" | "raise"`, default: `"warn"`) — A match without the output. `"raise"` raises `OutputMissingError`. Needs `to=`.
- **`fill_value`** (`str | None`, default: `None`) — Text for every row that has an input and would give `None`, whatever the cause. A filled row is still counted in the warning. Needs `to=`.
- **`on_error`** (`"raise" | "warn" | "null" | "keep"`, default: `"raise"`) — A row whose lookup failed. `"keep"` gives the input value. Diagnostic results report `error` for these rows. Configuration errors always raise.
- **`min_tier`**, **`prefer_types`** — Same as `resolve()`, applied to every row before `on_ambiguous`. A row below `min_tier` follows `on_no_match`.
- **`timeout`** (`float | None`, default: `None`) — Soft time budget in seconds, shared by all rows. Must be positive if set. Rows not reached in time are errors with the reason `timeout` and follow `on_error`, so the default raises `ResolutionTimeoutError`. Rows finished in time, and repeats of them, are kept. Your own capabilities can be asked about all rows first, so if the budget ends during those calls no row is matched. `None` gives each row the resolver's `default_timeout`, if set.

**Returns** — Native shape (e.g. `pd.Series`) when `to=` is given; `BulkResult` otherwise. A pandas column of text has the [text dtype](api.md#bulk) of your pandas version, whatever its values.

Identical inputs are deduplicated automatically — each unique value is resolved once.

**Example**

```python
import pandas as pd

# pd.Series(["DEU", "FRA", "NGA", nan])
r.bulk(
    pd.Series(["Germany", "France", "Nigeria", "zzznotacountry"]),
    to="iso3",
)
```

---

### `snap(*, query, candidates, max_distance=0.5, to=None, domain=None, context=None, timeout=None)`

Returns the closest match among `candidates`, as written there, or `None` when nothing clears the threshold. When the query is a name or code of several candidates, the answer is the one `resolve()` would choose if only the candidates existed, or `None` if it would find the query ambiguous. Inexact candidates that are equally close also give `None`.

A candidate that equals the query is the answer, also when it names no entity ("Other") or several ("Congo"). `domain` and `context` still leave out a candidate that is the ID, a code or a name only of entities outside them. With `to=`, such a candidate gives `None` unless it names one entity. See [`rk.snap`](api.md#snap) for the details.

**Parameters**

- **`query`** (`str`) — The string to match. Required.
- **`candidates`** (`list[str]`) — Entity IDs or free-text labels to match against. Required.
- **`max_distance`** (`float`, default: `0.5`) — How loose the match may be, from 0 to 1. A match needs a score of at least `1 - max_distance`. Up to `0.5`, the match must also be the answer of `resolve()`. Where `resolve()` finds several entities that it cannot tell apart, the only one among `candidates` is accepted. So is a part of a name that a search finds in no other loaded name ("Papua"), and a name of a record of your own with words cut short ("Univ of Nairobi"). Pass a larger value to get the closest candidate although `resolve()` would not give it, such as one that shares one word.
- **`to`** — Optional output of the matched entity (same semantics as `resolve()`). Omit it for the candidate. For the entity ID, pass `EntityRecord` and read `entity_id`.
- **`domain`**, **`context`** — Optional filters.
- **`timeout`** (`float | None`, default: `None`) — Time budget in seconds for the whole call, including the candidate labels and the context. Must be positive if set. `None` gives each label, and a country name in `context`, the resolver's `default_timeout`, if set. The search itself then has no limit.

**Returns** — The matching candidate as written in `candidates`, or its output for `to`, or `None`. If several candidates name the matched entity, the first of them is returned.

**Warns** — A `ResolvekitWarning` names the entity when the query was read by correcting its spelling.

**Raises** — `OutputMissingError` when the matched entity has no value for `to`, `ResolutionTimeoutError` when `timeout` runs out, and `ResolutionError` when the lookup of a candidate label fails, or when nothing matches and part of the search failed.

**Example**

```python
# "Germany"
r.snap(query="Allemagne", candidates=["Germany", "France", "Austria"])

# "country/DEU"
r.snap(
    query="Allemagne",
    candidates=["country/DEU", "country/FRA", "country/AUT"],
)
```

!!! warning "Heads up"
    `snap` matches the query against each candidate by resolving both sides, unless one equals the query. Entity IDs (`"country/DEU"`) work reliably. Free-text labels work when they resolve without ambiguity. When a query names an entity that only an ambiguous label can mean, the answer is `None`.

---

### `parse(text, *, domain=None, context=None, to=None, min_score=None, include_nil=False, correct_spelling=False, timeout=None)` { #resolverparse }

Finds the names and codes in a text and links each one to an entity. [`rk.parse`](api.md#parse) is the same call on the active resolver.

**Parameters**

- **`text`** (`str | int | float | None`): The text to scan. A missing value has no mentions. Required.
- **`domain`** (`str | list[str] | None`, default: `None`): Domains to search, as in `resolve()`.
- **`context`** (`ResolutionContext | dict | None`, default: `None`): Resolution hints, applied to every mention.
- **`to`** (`str | list[str] | None`, default: `None`): Output of each linked entity, stored in `ParsedEntity.output`.
- **`min_score`** (`float | None`, default: `None`): Lowest score to accept, from 0 to 1. `None` uses the threshold of each pack.
- **`include_nil`** (`bool`, default: `False`): Also return mentions below the threshold, with the status `no_match`.
- **`correct_spelling`** (`bool`, default: `False`): Also find [misspelt country names](../how-to/extract-entities-from-text.md#find-misspelt-country-names).
- **`timeout`** (`float | None`, default: `None`): Time budget in seconds. Mentions linked in time are kept, and [`timed_out`](api.md#parseresult) is set. `None` means no limit, whatever `default_timeout` is.

**Returns** a [`ParseResult`](api.md#parseresult), with the mentions in the order of the text.

**Raises** `TypeError` when `text` is neither text nor a number, `ValueError` when `min_score` is not between 0 and 1, and `UnknownDomainError` when a domain is not loaded.

**Example**

```python
[(m.surface, m.output) for m in r.parse("Travel from France to Brazil", to="iso3")]
# [('France', 'FRA'), ('Brazil', 'BRA')]
```

---

### `parse_bulk(values, *, domain=None, context=None, to=None, min_score=None, include_nil=False, correct_spelling=False, timeout=None)` { #resolverparse_bulk }

Applies `parse()` to every row of a column. [`rk.parse_bulk`](api.md#parse-bulk) is the same call on the active resolver.

**Parameters**

- **`values`**: A list, tuple, `pd.Series`, `pl.Series` or `numpy.ndarray` of texts. Required.
- **`timeout`** (`float | None`, default: `None`): Time budget in seconds, shared by all rows. Later rows may be missing when it runs out.
- The other parameters are those of [`parse()`](#resolverparse), and apply to every row.

**Returns** one [`ParseResult`](api.md#parseresult) for all rows. `row_idx` of each mention is the position of its row, counted from 0.

**Raises** the errors of `parse()`, and `TypeError` when `values` is not one of the types above or a cell is neither text nor a number.

**Example**

```python
[(m.row_idx, m.output) for m in r.parse_bulk(["Kenya and Peru", "Japan"], to="iso3")]
# [(0, 'KEN'), (0, 'PER'), (1, 'JPN')]
```

---

### `augment(data, *, link_on, columns=None, add_codes=None, add_aliases=None, add_attrs=None, valid_from=None, valid_until=None, on_miss="skip", namespace=None, return_report=False, cache=True)` { #resolveraugment }

Adds codes, names or attributes to the entities of this resolver, and returns a new resolver that has them. This resolver does not change. [How to bring your own data](../how-to/bring-your-own-data.md) has the steps.

**Parameters**

- **`data`**: Records, in any form that [`from_records()`](#resolverfrom_records) takes. Required.
- **`link_on`** (`list[str]`): What finds the entity of each row, in the order to try: code systems of this resolver, or `"name"` for its exact names. Required.
- **`columns`** (`dict[str, str] | None`, default: `None`): The column to read for `"name"`, `"id"` or a code system, if it has another name.
- **`add_codes`** (`list[str] | dict[str, str] | None`, default: `None`): Code columns to add. A dict maps each system to its column.
- **`add_aliases`** (`str | list[str] | None`, default: `None`): Columns of names to add.
- **`add_attrs`** (`list[str] | "rest" | None`, default: `None`): Attribute columns to add, or `"rest"` for every column that no other argument names.
- **`valid_from`**, **`valid_until`** (`str | None`, default: `None`): Columns of the dates of new entities. They do not change the dates of a loaded entity.
- **`on_miss`** (`"skip" | "mint" | "error"`, default: `"skip"`): What to do with a row that finds no entity. `"skip"` leaves it out, `"mint"` creates an entity, and `"error"` raises `RecordsError`.
- **`namespace`** (`str | None`, default: `None`): Prefix of the IDs of new entities. `None` uses the domain.
- **`return_report`** (`bool`, default: `False`): Return an [`AugmentResult`](api.md#augmentresult), which has the new resolver and the number of rows that were linked, created, skipped and ambiguous.
- **`cache`** (`bool`, default: `True`): Keep the built data on disk, and use it again for the same input.

**Returns** a `Resolver`, or an `AugmentResult` with `return_report=True`.

**Warns** with a `ResolvekitWarning` when no row was linked or added, when the table has no column for an entry of `link_on`, when it leaves out a row that `on_miss` does not ask to leave out, such as an ambiguous one, or when rows with dates link to a loaded entity.

**Raises**

- **`RecordsError`**: When a record cannot be used, or finds no entity with `on_miss="error"`. The error lists all of them.
- **`ValueError`**: When `link_on` is empty or names an unknown system, the data lacks a column that an argument names, or the resolver has several domains and the data does not say which one to extend.

**Example**

```python
base = Resolver.from_modules(module_ids=["geo.countries"])
extended = base.augment(
    [{"iso3": "KEN", "desk": "Nairobi"}],
    link_on=["iso3"],
    add_attrs=["desk"],
)
extended.entity("Kenya").attributes["desk"]   # "Nairobi"
```

---

### `warm()` { #resolverwarm }

```python
r.warm() -> None
```

Build all lazily-constructed indexes now and block until they are ready. Idempotent — calling it again when indexes are already built returns immediately. Thread-safe.

By default, `Resolver` construction starts a background daemon thread that pre-builds the SymSpell typo index and the lists of accented place and organization names (see the `warm=` [shared option](#shared-options)). Call `warm()` when you need the resolver to be fully ready before processing begins — for example, in server startup or before a batch pipeline runs.

```python
from resolvekit import Resolver

r = Resolver.auto()
r.warm()            # block here until all indexes are ready
r.resolve("France")   # no index-build latency
```

To warm the active resolver, use [`rk.warm()`](api.md#warm).

---

### `suggest(prefix, *, top_k=10, domain=None, entity_type=None, to=None, fuzzy="auto", context=None, timeout=None)` { #resolversuggest }

Returns a ranked typeahead suggestion list for `prefix`. Built for per-keystroke autocomplete: it bypasses the resolve pipeline and the query cache, never raises a thresholded verdict, and returns `[]` for empty, whitespace-only, or below-floor prefixes. A module-level `rk.suggest()` wrapper is also available — see [`rk.suggest`](api.md#suggest).

**Parameters**

- **`prefix`** (`str`) — Partial query string. Truncated to the resolver's max query length before normalization. Required.
- **`top_k`** (`int`, default: `10`) — Maximum suggestions to return. Clamped to `[1, 100]`.
- **`domain`** (`str | list[str] | None`, default: `None`) — Domain (`"geo"`, `"org"`), as in [`resolve`](api.md#resolve). A dotted value like `"geo.country"` raises `ValueError` — pass it via `entity_type=` instead.
- **`entity_type`** (`str | list[str] | None`, default: `None`) — Entity types to return, with their subtypes (`"geo.country"`, `["geo.country", "geo.region"]`, `"geo"`). A type that no loaded module has matches nothing and raises a `ResolvekitWarning`.
- **`to`** (`str | list[str] | None`, default: `None`) — Output code system or name variant for the `display` field (`"iso3"`, `"name:fr"`), an attribute, or a list of them as a fallback chain. `None` renders `display` from the `canonical_name`. When an entity lacks the output, `display` is `None`.
- **`fuzzy`** (`"auto" | "always" | "never"`, default: `"auto"`) — Fuzzy-matching policy. `"auto"` runs fuzzy on tiers with at most 25,000 eligible names, excluding `geo.city` and `geo.admin2`–`geo.admin5` in the `geo` domain (those still get exact/prefix matching). `"always"` forces fuzzy regardless of the gate. `"never"` does prefix/infix only. Fuzzy matches are misspelt names or misspelt starts of names, with [one to three typos](../how-to/build-typeahead-autocomplete.md#tolerate-typos) depending on the length of the text.
- **`context`** (`ResolutionContext | dict | None`, default: `None`) — Hints for your own [rerankers](../how-to/rerank-candidates.md), as `{"hints": {...}}`.
- **`timeout`** (`float | None`, default: `None`) — Per-call time budget in seconds. Exceeding it returns partial results, which can be an empty list, with a `ResolvekitWarning` rather than an error. `0` returns `[]` without a warning. A reranker that is running is not interrupted. `None` = the resolver's `default_timeout`, if set. Negative, infinite and NaN values raise `ValueError`.

**Returns** — `list[SuggestionResult]`, sorted best-first (see [`SuggestionResult`](api.md#suggestionresult)), length at most `top_k`. Never a verdict; an empty list means no suggestions.

**Raises**

- **`UnknownDomainError`** — When `domain` names a domain that is not loaded.
- **`ValueError`** — When `fuzzy` is not one of its values, `domain` is an empty list or contains a dotted name, nothing loaded has an output named in `to=` (an `UnknownOutputError`, which subclasses `ValueError`), or `entity_type` is an empty list, a blank type or a renamed type.
- **`TypeError`** — When `context=` holds a filter, or `entity_type` is not a string or a collection of strings. Narrow the suggestions with `domain` or `entity_type`.
- **`UnknownContextKeyError`** — When no capability reads a hint in `context`.
- **`ResolverClosedError`** — When the resolver has been closed.

**Example**

```python
from resolvekit import Resolver

r = Resolver.lite()

# Prefix match, ranked best-first:
for s in r.suggest("unit", top_k=3):
    print(s.canonical_name, s.entity_id, s.match_class.value)
# United States         country/USA   exact_prefix
# United Kingdom        country/GBR   exact_prefix
# United Arab Emirates  country/ARE   exact_prefix

# Typo-tolerant under fuzzy="auto":
for s in r.suggest("germny", top_k=2):
    print(s.canonical_name, s.match_class.value, s.fuzzy_score)
# Germany                     fuzzy  83.33333333333334
# German Democratic Republic  fuzzy  83.33333333333334

# Filter to countries and render display as ISO-3:
for s in r.suggest("united", top_k=3, entity_type="geo.country", to="iso3"):
    print(s.display, s.highlight_ranges)
# USA   []
# GBR   []
# ARE   []
```

!!! note
    The entity whose code is the text, as `resolve()` reads it, comes first: `"CHE"` gives Switzerland. The others are ranked by a cascade — `match_class`, then whole-name matches (the query equals the name in full, so typing an acronym like `"EU"` or `"NATO"` surfaces that entity first), then typo count, then current places before states that no longer exist, then prominence (where the tier carries it, and less of it for a match on a name other than the displayed one, unless the query is misspelt), then name length. `SuggestionResult.ranking_quality` reports `"ranked"` in the `geo` domain for countries, subregions, regions, continental unions, cities and `geo.admin1` to `geo.admin5`, which have prominence data, and `"unranked"` for all other types and domains. See [`SuggestionResult`](api.md#suggestionresult) and [`MatchClass`](api.md#matchclass).

!!! warning "Heads up"
    `highlight_ranges` offsets are Unicode **code-point** offsets into `display`, not UTF-16. JavaScript strings are UTF-16; convert before slicing in the browser, or a span past a non-BMP character lands wrong. Fuzzy matches and alias-only matches return an empty `highlight_ranges`.

See [How to build typeahead autocomplete](../how-to/build-typeahead-autocomplete.md) for end-to-end recipes.

---

### `entity(text_or_id, *, domain=None, from_system=None)`

Looks up a fully hydrated `EntityRecord` by text, entity ID, or code.

Resolution order: (1) a code in the system that `from_system=` names, (2) entity ID if `text_or_id` looks like `"domain/Value"`, (3) free-text resolution. If the text is ambiguous and is the ID of one candidate, current or retired, that candidate is the answer. `domain=` limits all three to the domains you name. When two domains hold the same entity ID, pass it to select one. With `from_system=`, the entity is the one that [`resolve()`](api.md#resolve) finds for the same code. [`PreferTypes`](../how-to/configure-matching.md#prefer-an-entity-type) breaks no ties here.

**Returns** — `EntityRecord | None`. `None` and blank text match nothing.

**Raises**

- **`TypeError`** — When `text_or_id` is neither text nor a number.
- **`UnknownCodeSystemError`** — When no loaded pack has `from_system`. A code that matches nothing returns `None`.
- **`UnknownDomainError`** — When `domain` names a domain that is not loaded.
- **`AmbiguousResolutionError`** — When the lookup matches multiple entities.
- **`ResolverClosedError`** — When the resolver has been closed.

**Example**

```python
r.entity("France")                          # by name
r.entity("country/FRA")                     # by entity ID
r.entity("DE", from_system="iso2")          # by ISO 3166-1 alpha-2
r.entity("Q30", from_system="wikidata")     # by any code system
```

---

### `names(*, domain=None)` { #resolvernames }

Iterates over the stored names, as written, with their entity IDs. To build an index for a capability, use [`Catalogue.names()`](api.md#catalogue) in `open()`. An entity has one pair for each of its names. The order is not specified, and a pair can occur more than once.

**Parameters**

- **`domain`** (`str | list[str] | None`, default: `None`) — Restrict the names to these domains. `None` covers every loaded domain.

**Returns** — `Iterator[tuple[str, str]]` of `(name, entity_id)`. You can query the resolver while you read it. Read it before closing the resolver.

**Raises**

- **`UnknownDomainError`** — When `domain` names a domain that is not loaded.
- **`ResolverClosedError`** — When the resolver has been closed.

**Example**

```python
from resolvekit import Resolver

with Resolver.from_records(
    [{"key": "A17", "name": "Aster Marine"}], id="key", name="name"
) as r:
    print(list(r.names()))  # [('Aster Marine', 'custom/A17')]
```

The examples below use `r = Resolver.auto()`.

---

### `group(name, *, source=None, as_of=None)` { #resolvergroup }

Opens one group. See [`group`](api.md#group) in the module-level reference for the parameters, the returned [`Group`](api.md#group-class) and the errors.

```python
r.group("EU").countries(to="iso3")    # 27 ISO-3 codes: ['AUT', 'BEL', ...]
```

---

### `groups(name=None, *, source=None, member=None, as_of=None, reuse=None)` { #resolvergroups }

Lists the groups that match every argument given. See [`groups`](api.md#groups).

```python
r.groups(member="Kenya", source="World Bank")
```

### `group_of(values, *, source, as_of=None, from_system=None)` { #resolvergroup-of }

Returns the name of the group that holds each value. See [`group_of`](api.md#group-of).

```python
r.group_of(["Kenya", "France"], source="World Bank income groups")
# ['Lower middle income', 'High income']
```

These methods also raise `ResolverClosedError` when the resolver has been closed. Published groups are available in every resolver. `Group.countries()`, and names in `contains()` and `group_of()`, need a module that has countries, such as `geo.countries`.

---

### `related(entity_or_id, *, relation=None, as_of=None, to=None)`

Follow an entity's relation edges and return the resolved target entities, deduped, in edge order. The published groups of a country are not edges. List them with `groups(member="Germany")`.

**Parameters**

- **`entity_or_id`** (`str | EntityRecord`) — The entity whose relations to traverse. An `EntityRecord` is used directly. A string is matched by exact entity ID (e.g. `"country/DEU"` or `"EuropeanUnion"`) then by exact name or alias, with no fuzzy matching. Names ignore case and follow each pack's normalization, so any stored name is accepted. A name or ID that several entities own raises `AmbiguousResolutionError`. Pass an `EntityRecord` to select one.
- **`relation`** (`str | None`, default: `None`) — Filter to a specific edge type (`"contained_in"`, `"member_of"`, `"subsidiary_of"`, `"succeeded_by"`, `"shares_code:<system>"`). `None` follows all edge types. A type that no loaded module has gives an empty list and a `ResolvekitWarning`.
- **`as_of`** (`date | None`, default: `None`) — Hard point-in-time filter: only include edges whose validity window `[valid_from, valid_until)` contains this date. `None` returns all edges regardless of time.
- **`to`** (`str | None`, default: `None`) — Pivot each resolved entity to a code or attribute (e.g. `"iso3"`, `"name"`). Must be a scalar pivot; passing a list-valued system like `"aliases"` raises `UnknownOutputError`. When set the return type changes to a list of values, with attributes in their stored type and `None` where one is missing.

**Returns** — `list[EntityRecord]` when `to=None`; a list of values, with attributes in their stored type and `None` where one is missing when `to=` is set. Edges whose `target_id` cannot be resolved are omitted. Duplicates are deduplicated by resolved entity ID, preserving first-seen edge order.

**Raises**

- **`EntityNotFoundError`** — String `entity_or_id` matches no entity.
- **`AmbiguousResolutionError`** — String `entity_or_id` matches more than one entity by exact name.
- **`UnknownOutputError`** — `to=` names an unknown output, or one that is a list.
- **`ResolverClosedError`** — When the resolver has been closed.

**Example**

```python
from resolvekit import Resolver, EntityNotFoundError

r = Resolver.lite()
germany = r.entity("Germany")

# EntityRecord input
parents = r.related(germany, relation="contained_in")
[p.canonical_name for p in parents]
# ['Western Europe']

# String input — same result
parents = r.related("Germany", relation="contained_in")

# Pivot to ISO-3 codes
codes = r.related("Germany", relation="contained_in", to="iso3")
# [None]  (Western Europe has no iso3 code)

# Unknown entity raises, not silent empty
try:
    r.related("NoSuchPlaceXYZ")
except EntityNotFoundError:
    pass
```

---

### `within(container, *, entity_type=None, recursive=True, max_depth=None, as_of=None, to=None)`

Walk the containment graph and return entities geographically contained in `container`. Without a limit on the depth, the walk follows `in_country` links too, so a country has its cities when the areas in between are not loaded. A territory is within its sovereign's country, but it does not inherit that country's regions, unions or statistical groups. Guam is within the United States and Micronesia. It is not within Northern America. `within("EU", entity_type="geo.country")` returns the 27 member states. The container itself is not in the result.

**Parameters**

- **`container`** (`str | EntityRecord | Group`) — The region or group to walk. A string is matched by exact entity ID, then by exact name or alias, with no fuzzy matching. If nothing has the name, "the" and words for members are left out if they stand around the name of a group or a region, as in "the EU countries". A group, published or from your own data, contains its members, the entities with a `contained_in` link to it, and the places inside both. Give its ID, its name or a [`Group`](api.md#group). The name of a region follows [the rule below](#what-the-name-of-a-region-means). An area that a `contained_in` link puts a group in does not contain the group's members. Add a link for each country instead.
- **`entity_type`** (`str | list[str] | None`, default: `None`) — Filter the **output** to these entity types only. Each is a full type or the name of a domain, such as `"geo"`. A type that no loaded module has raises a `ResolvekitWarning`. A place that two loaded modules have, such as Munich, counts for both types. Intermediate nodes are still traversed regardless of their type. Pass `"geo.country"` to collect countries, `"geo.subregion"` for UN M.49 sub-regions. `None` returns all descendant types.
- **`recursive`** (`bool`, default: `True`) — When `True`, traverses the full containment subtree. When `False`, returns only direct children.
- **`max_depth`** (`int | None`, default: `None`) — Cap traversal depth. `None` means no limit.
- **`as_of`** (`date | numpy.datetime64 | str | None`, default: `None`) — Hard point-in-time filter on containment edges. `None` means today, as in `group()`, so dissolved states such as Czechoslovakia appear only when you pass an earlier date. The members of a group are those on this date, so `within("EU", entity_type="geo.country", as_of="2018-01-01")` returns 28 countries. A `Group` keeps its own date when `as_of` is `None`.
- **`to`** (`str | None`, default: `None`) — Pivot each result to a scalar code or attribute (e.g. `"iso3"`, `"name"`). When set, the return type changes to a list of values, with attributes in their stored type and `None` where one is missing.

**Returns** — `list[EntityRecord]` when `to=None`; a list of values, with attributes in their stored type and `None` where one is missing when `to=` is set.

**Raises**

- **`EntityNotFoundError`** — `container` matches no entity.
- **`AmbiguousResolutionError`** — `container` matches more than one entity by exact name.
- **`AmbiguousGroupError`** — `container` is a name that several groups have, and no region with that name has any of their members.
- **`GroupCoverageError`** — `container` is a group whose published list does not go back to `as_of`.
- **`UnknownOutputError`** — `to=` names an unknown output, or one that is a list.
- **`ValueError`** — `entity_type` is an empty list, a blank type or a renamed type.
- **`TypeError`** — `entity_type` is not a string or a collection of strings.
- **`ResolverClosedError`** — When the resolver has been closed.

A group whose source does not allow every use gives a [`GroupTermsWarning`](api.md#grouptermswarning).

#### What the name of a region means

The name of a region means the group that [`group()`](api.md#group) opens. The ID of a region means the entity with that ID and the places linked to it.

- If the region in the data has every member of the group, `within()` uses the region. The region also has the places that the publisher leaves out, such as Kosovo in Europe, and takes dates before the published list.
- Otherwise `within()` uses the members of the group. `within("North America")` has 41 countries, and `within("wikidataId/Q49")` has the 5 of Northern America.
- If several publishers use the name for different countries, `within()` uses the one region with that name that has any of them, such as the UN's Southern Asia for "South Asia". If there is none, it raises `AmbiguousGroupError`, as for `"MENA"`. Pass a `Group` to choose.
- A name in your own data means your record, before any region or group, if a `contained_in` or `member_of` link in your data points to that record. A record with nothing linked to it leaves its name to the region or the group.
- The name of a country means the country. `within("America")` lists the places in the United States. `parent_ids` needs the ID of a country, such as `country/USA`.

!!! note
    `geo.subregion` means a UN M.49 sub-region, such as Western Africa, with an ID like `m49/155`. `geo.region` means another area in the statistics of the UN, the World Bank or the OECD, such as "Africa, regional" or Scotland. Few areas of that type have a link to a region, and `within("Africa", entity_type="geo.region")` is empty.

**Example**

```python
from resolvekit import Resolver

r = Resolver.auto()  # or Resolver.lite() for country-level geo only

# The UN M.49 sub-regions of Africa:
[e.canonical_name for e in r.within("Africa", entity_type="geo.subregion")]
# ['Western Africa', 'Eastern Africa', 'Northern Africa', 'Middle Africa',
#  'Southern Africa', 'Sub-Saharan Africa']

# Countries in a sub-region, as ISO 3166-1 alpha-3 codes:
r.within("Eastern Africa", entity_type="geo.country", to="iso3")
# ['ATF', 'BDI', 'COM', 'DJI', 'ERI', 'ETH', 'IOT', 'KEN', 'MDG', 'MOZ', 'MUS',
#  'MWI', 'MYT', 'REU', 'RWA', 'SOM', 'SSD', 'SYC', 'TZA', 'UGA', 'ZMB', 'ZWE']

# Every country on a continent:
len(r.within("Africa", entity_type="geo.country", to="iso3"))   # 60

# Get the sub-region node itself — within() returns descendants, not the node:
e = r.entity("Western Europe")   # EntityRecord, entity_id 'm49/155', type 'geo.subregion'
r.within("Western Europe", entity_type="geo.subregion")   # [] — no sub-region children
r.within("Western Europe", entity_type="geo.country")     # countries in Western Europe
```

!!! note
    `within()` is available only on `Resolver` instances. There is no module-level `rk.within()`. Call it via `rk.default().within(...)` when you need a one-off call without constructing a resolver explicitly.

---

### `diagnostics.unresolved_relations(entity_or_id, *, relation=None)` { #diagnostics-unresolved-relations }

Return relation edges whose `target_id` does not resolve in the currently loaded packs.

This is a diagnostics method, not a traversal method. It surfaces dangling edges — targets that exist in the data but aren't loaded or weren't canonicalized. All edges (including temporally expired ones) are reported; filter on `valid_until` yourself if needed.

**Parameters**

- **`entity_or_id`** (`str | EntityRecord`) — The entity to inspect. Resolved the same deterministic way as `related()`.
- **`relation`** (`str | None`, default: `None`) — Restrict to a specific edge type. `None` returns all types. A type that no loaded module has gives an empty list and a `ResolvekitWarning`.

**Returns** — `list[dict[str, object]]`. Each dict has keys `"relation_type"`, `"target_id"`, `"valid_from"`, `"valid_until"`.

**Raises** — `EntityNotFoundError`, `AmbiguousResolutionError`, `ResolverClosedError` (same conditions as `related()`).

**Example**

```python
from resolvekit import Resolver

# On a complete resolver, nothing dangles:
r = Resolver.lite()
r.diagnostics.unresolved_relations("Germany", relation="contained_in")
# []

# Load a partial pack set and edges into the missing packs surface. Here
# geo.regions is loaded without geo.continents, so Western Europe's
# containment edge points at a continent that isn't present:
p = Resolver.from_modules(module_ids=["geo.regions"])
dangling = p.diagnostics.unresolved_relations("m49/155", relation="contained_in")  # Western Europe
for edge in dangling:
    print(edge["relation_type"], edge["target_id"])
# contained_in wikidataId/Q46
```

!!! info "Why"
    Dangling edges reflect targets that are not present in or were not loaded into the current pack set. Whether an edge resolves depends on which modules are loaded and how the data build populated the target IDs. `unresolved_relations` surfaces exactly which edges are affected.

---

## Properties

### `domains`

`list[str]` — Sorted domain pack IDs loaded by this resolver.

```python
Resolver.auto().domains   # ['geo', 'org']
Resolver.lite().domains   # ['geo']
```

---

### `info`

`ResolverInfo` — Structured metadata about this resolver instance.

```python
r = Resolver.auto()
r.info.data_version         # "2026.12"
r.info.resolvekit_version   # "0.1.14"
r.info.data_versions        # {"geo": {"geo.countries": {"data_version": "2026.12", ...}}}
r.info.domains              # ("geo", "org")
r.info.closed               # False
r.info.cache                # CacheInfo(hits=..., misses=..., maxsize=1024, currsize=...)
```

`data_versions` has an entry for each loaded module, and for the data of each `augment()` call, whose `data_version` is `None`.

---

### `diagnostics`

Debugging namespace. Not for production resolution.

**`diagnostics.inspect(text, *, domain=None)`** — Returns an `InspectionReport` showing exact code matches, exact name matches, and top-5 fuzzy candidates, unfiltered by the score threshold. Code matches are ordered by the name of the code system, and each entity is listed once. Useful when a query resolves unexpectedly. A domain that is not loaded raises `UnknownDomainError`.

**`diagnostics.search(text, *, top_k=10, domain=None, context=None)`** — Runs the full pipeline without the decision step. Returns a `list[CandidateSummary]`, bypassing the cache. With one pack, the list is ordered by score. Across packs, it is ordered by match tier, then score. A domain that is not loaded raises `UnknownDomainError`.

**`diagnostics.unresolved_relations(entity_or_id, *, relation=None)`** — Returns relation edges whose `target_id` does not resolve in the loaded packs. See [`diagnostics.unresolved_relations`](#diagnostics-unresolved-relations) for the full contract.

**`diagnostics.cache.info()`** — Returns `CacheInfo(hits, misses, maxsize, currsize)`, or `None` when `cache_size=0`.

**`diagnostics.cache.clear()`** — Evicts all cache entries and resets hit/miss counters. No-op when the cache is off.

```python
r.diagnostics.inspect("Germany")
r.diagnostics.search("Ger", top_k=3)
r.diagnostics.unresolved_relations("Germany", relation="contained_in")
r.diagnostics.cache.info()   # CacheInfo(hits=0, misses=0, maxsize=1024, currsize=0)
r.diagnostics.cache.clear()
```

---

### `code_systems()`

`frozenset[str]` — All code system names known to the loaded packs (e.g. `"iso3"`, `"iso2"`, `"dcid"`, `"wikidata"`).

---

### `available_entity_types()`

`frozenset[str]` — All entity types in the loaded data, such as `"geo.country"`. They include the types of your own records.

---

## Next

[Module-level API](api.md) — The convenience functions (`rk.resolve`, `rk.bulk`, `rk.entity`, etc.) that use the active resolver. Prefer these in notebooks and one-off scripts.

[Offline-first and data packs](../explanation/offline-and-data-packs.md) — Why resolution is local-only, how bundled and remote modules differ, and how to control the install footprint.
