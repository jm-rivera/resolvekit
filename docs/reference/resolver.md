# `Resolver`

*As of v0.1.*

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

Like bare `Resolver.auto()`, the `domains=` form leaves out the remote tiers (the admin and cities packs), downloaded or not. For a fixed country-level geo resolver with the smallest footprint, use [`Resolver.lite()`](#resolverlite) instead.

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
result.confidence  # 0.9078...
result.status      # <ResolutionStatus.resolved: 'resolved'>
```

This is how [downloaded modules](api.md#download) are loaded:

```python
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

A domain other than `geo` and `org` uses the matching rules of `custom`, unless a pack is registered for it. Pass `domains=` to load only some domains.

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

| `source` | Data selection |
| --- | --- |
| `"auto"` | Load the installed modules whose data ships with their package. Supply `domains` to filter by domain. |
| `"lite"` | Use the curated country-level selection or supply `module_ids`. |
| `"modules"` | Supply `module_ids` and an optional `domains` filter. |
| `"datapacks"` | Supply `datapack_paths` and an optional `domains` filter. Relative paths start from the working directory. |
| `"records"` | Supply a `RecordSource` and bind its named table through `inputs=`. |

Python recipes can infer `source` from exactly one of `module_ids`, `datapack_paths`, or `records`. Set `source` explicitly for `"auto"` and `"lite"`. Put serializable settings in the spec. Pass a custom `trace` sink, `normalizer` or `sqlite_tuning` to `Resolver.from_spec()` in Python. `sentinel_blocklist` in the spec takes a `SentinelBlocklist` or `None`, and the same argument to `Resolver.from_spec()` replaces it.

`inputs` binds each named table. A recipe stores a custom `Matcher` without its function, so pass the same [matchers](api.md#matcher) again with `matchers=[...]`. Opening raises `ValueError` if one is missing, unknown or different from the saved one. `return_report=True` returns a dictionary with an [`AugmentResult`](api.md#augmentresult) for each overlay, and each one holds the opened resolver.

See [Rebuild a resolver from a recipe](../how-to/rebuild-a-resolver.md) for versioned JSON, named records, and ordered overlays.

---

### Resolver inspection and replay

| Method or property | Purpose |
| --- | --- |
| `resolver.capabilities` | Frozen matching declarations. |
| `resolver.profile` | Effective matching, decision, and availability details. `resolver.profile.settings` is a [`ResolverSettings`](api.md#resolversettings) with the output, timeout, routing and input options. |
| `resolver.variant(capabilities=...)` | Independently open the same catalogue with a replacement capability selection. |
| `resolver.fingerprint()` | Verify and identify the effective catalogue and plan. A custom `Matcher` needs a `version`. |
| `resolver.snapshot()` | Retain verified data and options for independent opens or export. |
| `Resolver.from_bundle(path, *, strict=False, matchers=())` | Open an exported snapshot bundle. `strict=True` refuses a different runtime. `matchers` supplies the custom matchers of the exported resolver. |

See [Configure matching](../how-to/configure-matching.md) and [Deploy a verified resolver](../how-to/deploy-a-resolver.md).

---

## Shared options

The four data-loading constructors accept these keyword arguments. With `from_spec()`, put serializable settings in the spec and pass runtime objects separately.

| Option | Type | Default | Description |
|---|---|---|---|
| `routing_mode` | `RoutingMode` | `AUTO` | How queries without `domain=` are dispatched across packs. |
| `cache_size` | `int` | `1024` | LRU result cache entries. `0` disables the cache. |
| `capabilities` | `Sequence[Capability]` | Pack defaults | Select matching and decision behavior. See [Configure matching](../how-to/configure-matching.md). |
| `default_timeout` | `float | None` | `None` | Default per-call timeout in seconds. `None` means no limit. Zero, negative, infinite and NaN values raise `ValueError` when the resolver is built. `bulk()` applies it to each row, and `snap()` to each candidate label. `parse()` and `parse_bulk()` do not use it. |
| `sentinel_blocklist` | `SentinelBlocklist | None` | `DEFAULT_BLOCKLIST` | Junk-input blocklist. `None` disables it. |
| `default_to` | `str | list[str] | None` | `None` | Default output code system or name variant applied to every `resolve()`, `bulk()`, and `snap()` call. A string (`"iso3"`) or a list for a fallback chain (`["iso3", "name"]`). `None` = return raw `ResolutionResult` (default behavior). |
| `on_missing` | `Literal["raise", "null", "auto"]` | `"auto"` | Miss policy when the default output chain has no value for a resolved entity. `"auto"` = raise for scalar `resolve()`/`snap()`, null + `UserWarning` for `bulk()`; `"raise"` = always raise `OutputMissingError`; `"null"` = always return `None`. |
| `warm` | `bool` | `True` | Start a background daemon thread during construction that pre-builds all lazily-constructed indexes (the SymSpell typo index and the list of accented place names). `False` keeps construction fully lazy; the index builds on the first query that reaches the fuzzy tier. See [`Resolver.warm()`](#resolverwarm). |

!!! warning "Heads up"
    Use one `Resolver` per worker thread for concurrent workloads. The query cache preserves case, whitespace, context, domain and any explicit input system. Raw and projected outputs reuse a decision. A request for an entity attaches a record after that lookup. A timed call can reuse a stored decision, and stores its own only if it finishes in time. Detailed diagnostics and queries longer than `max_query_length` bypass the decision cache. Errors and unranked exact-code collisions are never stored.

    ```python
    # ✅ One resolver per worker
    def worker():
        r = Resolver.auto()
        ...

    # ✅ Shared resolver, cache disabled
    r = Resolver.auto(cache_size=0)
    ```

**Threshold** — Set the minimum score with `capabilities=[ConfidenceThreshold(value)]`. A `NO_MATCH` result caused by a score below the threshold still carries `result.confidence` equal to the top candidate's calibrated score. This lets you distinguish a near-miss (`confidence=0.66`) from a true no-candidate (`confidence=None`).

**`sentinel_blocklist`** — Inputs like `"unknown"`, `"n/a"`, and `"null"` return `NO_MATCH` without running the pipeline. Extend the defaults:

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

`close()` releases the underlying SQLite stores. It's idempotent — calling it twice is safe. Calling `resolve()` after `close()` raises `RuntimeError`.

---

## Methods

### `resolve(text, *, to=UNSET, as_result=False, domain=None, context=None, from_system=None, include_entity=False, timeout=None, min_tier=None, prefer_types=UNSET)`

Resolves a single string.

**Parameters**

- **`text`** (`str`) — The text or code to resolve. Required.
- **`to`** (`str | list[str] | type[EntityRecord] | None`, default: `UNSET`) — Controls the return type. `UNSET` (omitted) activates the resolver's configured `default_to` spec when set, or returns a raw `ResolutionResult` when no default is configured. `None` (explicit) always returns a `ResolutionResult`. A code system name (`"iso3"`, `"dcid"`) returns that code string. An attribute name (`"flag"`, `"name"`, or one from your own data) returns that attribute in its stored type. `EntityRecord` returns the full entity object. A list such as `["iso3", "name"]` is a fallback chain: the first value the entity has is returned as text, and the chain takes the same names as [`to()`](#resolver-to). A per-call `to=` overrides any configured `default_to`.
- **`as_result`** (`bool`, default: `False`) — Return the full `ResolutionResult` even when a `default_to` is configured — equivalent to `to=None`. Raises `ValueError` when combined with an explicit non-`None` `to=`.
- **`domain`** (`str | list[str] | None`, default: `None`) — Search only this domain (`"geo"`) or list of domains, in any routing mode. It takes precedence over the domains that `entity_types` implies. A domain that is not loaded raises `UnknownDomainError`.
- **`context`** (`ResolutionContext | dict | None`, default: `None`) — Resolution hints. Accepts a [`ResolutionContext`](api.md#resolutioncontext) or a plain `dict` with shorthand keys (`country`, `entity_types`, `parent_ids`, `languages`, `attributes`, `as_of`). Unknown dict keys raise `UnknownContextKeyError`. `parent_ids` takes the ID or the name of a group or region, by the [rule of `within()`](#what-the-name-of-a-region-means). An entity type or parent ID that nothing loaded can match, or a country code that no loaded country has, raises a `UserWarning`. When `as_of` is set, acts as a hard point-in-time filter: entities outside their `[valid_from, valid_until)` window are dropped, and a closed organization found by exact name or explicit code is replaced by its recorded successor.
- **`from_system`** (`str | None`, default: `None`) — Treat the input as a code in this system. Accepts any system known to the loaded packs (`code_systems()` lists them); common ones are `"iso2"`, `"iso3"`, `"iso_numeric"`, `"dcid"`, `"wikidata"`. An unknown system raises `UnknownCodeSystemError`. Skips name resolution.
- **`include_entity`** (`bool`, default: `False`) — Populate `result.entity` with the full `EntityRecord`. Without it, `result.iso2`, `.iso3`, `.name` and `.flag` read the entity when you use them, so the resolver must still be open. When `to=` is set or a default spec is active, this is forced `True` internally. Note: the module-level `rk.resolve()` defaults this to `True` for notebook ergonomics; `Resolver.resolve()` defaults to `False`.
- **`timeout`** (`float | None`, default: `None`) — Per-call limit in seconds. Overrides `default_timeout`. Must be positive if set. The deadline is cooperative. A blocking store operation, including a wait for a SQLite connection, can delay the timeout response.
- **`min_tier`** (`"exact" | "acronym" | "fts" | None`, default: `None`) — Weakest kind of match to accept. `"exact"` accepts codes and names, including aliases. `"acronym"` adds acronym matches and `"fts"` adds full-text matches. Fuzzy matches, spelling corrections and [suggestions](api.md#matcher) never qualify, even when a weaker full-text match supports them. A national agency's abbreviation of up to three letters, such as `"KFW"`, counts as a name only when `country` or `parent_ids` gives its donor. Weaker candidates are dropped, and an input with none left returns no match with the reason `below_min_tier`. Any other value raises `ValueError`.
- **`prefer_types`** (`str | Collection[str] | None`, default: `UNSET`) — Entity type, or a collection of them, that breaks a tie, such as `"org.development_finance_provider"`. An ambiguous result resolves when exactly one entity that carries the query as a code or name has one of these types or a subtype. Duplicate records of one institution are merged first, so use `entity_types` to reach a merged one. A type that no loaded module has does nothing and raises a `UserWarning`. Other results do not change. When omitted, the resolver's [`PreferTypes`](../how-to/configure-matching.md#prefer-an-entity-type) capability applies. `None` leaves ties unbroken.

**Returns**

- `to=UNSET` + no `default_to` configured → `ResolutionResult`.
- `to=UNSET` + `default_to` configured → `str | None` (pivoted output, or raise/null per `on_missing`).
- `to=None` or `as_result=True` → `ResolutionResult`.
- `to="iso3"` (or any scalar code/attribute) → `str | None`.
- `to=EntityRecord` → `EntityRecord | None`.
- `to=[...]` → `str | None`.

**Raises**

- **`AmbiguousResolutionError`** — When `to=` is set and the result is ambiguous.
- **`OutputMissingError`** — When the entity has no value for `to=`, or for any name in a `to=` list. The resolver's `on_missing` does not apply to `to=`. When a `default_to` spec is active instead, this is raised under `on_missing="raise"` or `"auto"`.
- **`ResolutionError`** — When an output was requested and the lookup failed, for example by exceeding `timeout`. With `to=None` the result has status `error` instead.
- **`UnknownCodeSystemError`** — When the entity lacks `to=` and nothing loaded has a code system or attribute of that name. A list with such a name raises `UnknownOutputError`.
- **`ValueError`** — When `as_result=True` is combined with an explicit `to=`, when `timeout <= 0`, or when `min_tier` is not a known tier.
- **`RuntimeError`** — When the resolver has been closed.

!!! note
    `resolve_id()` and `require_id()` always return the entity ID string regardless of any configured `default_to`. The bound output spec has no effect on those methods.

---

### `to(output, *, on_missing="auto")` { #resolver-to }

```python
r.to(
    output: str | list[str],
    *,
    on_missing: Literal["raise", "null", "auto"] = "auto",
) -> OutputView
```

Return an `OutputView` bound to `output`. All resolution calls through the view apply the output spec automatically.

**Parameters**

- **`output`** (`str | list[str]`) — Target code system, attribute or name variant (e.g. `"iso3"`, `["iso3", "name"]`, `"name:fr"`). The name grammar accepts `name`, `name:<lang>`, `name:<kind>`, and optionally `name:<kind>:<script>`. `<kind>` ∈ {`canonical`, `alias`, `endonym`, `exonym`, `acronym`} (`abbr` is accepted as an alias for `acronym`). Kind tokens resolve only for packs that carry the corresponding name kind; the bundled packs provide canonical names, per-language names (`en`, `fr`, `es`, `de`, `ru`, `ja`, `it`, `pt`, `zh`, `ar`), and aliases. Required.
- **`on_missing`** (`"raise" | "null" | "auto"`, default: `"auto"`) — Miss policy. `"auto"` = raise for scalar, null + `UserWarning` for bulk; `"raise"` = always raise `OutputMissingError`; `"null"` = always return `None`.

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
iso3.bulk(values=["France", "Germany"])  # → ["FRA", "DEU"]
iso3.snap(query="Tanzanya", candidates=["country/TZA", "country/ZMB"])  # → "TZA"
```

See also [`OutputView`](api.md#outputview) for the full method list.

---

### `resolve_id(text, *, on_ambiguous="raise", from_system=None, domain=None, context=None, timeout=None, min_tier=None, prefer_types=UNSET)`

Resolves text and returns the entity ID string, or `None`.

**Parameters**

- **`text`** (`str`) — Text to resolve. Required.
- **`on_ambiguous`** (`"raise" | "null" | "best"`, default: `"raise"`) — Controls what happens when the input matches multiple entities. `"raise"` raises `AmbiguousResolutionError`. `"null"` returns `None`. `"best"` returns the top candidate's entity ID.
- **`from_system`** (`str | None`, default: `None`) — Force code-system lookup. Same semantics as `resolve()`.
- **`domain`**, **`context`**, **`timeout`**, **`min_tier`**, **`prefer_types`** — Same as `resolve()`. Both rules apply before `on_ambiguous`.

**Returns** — Entity ID string (`"country/DEU"`), or `None` on no match or ambiguity (`on_ambiguous="null"`).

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

**Raises**

- **`AmbiguousResolutionError`** — When resolution is ambiguous.
- **`ResolutionError`** — For any non-resolved result (no match, error).
- **`RuntimeError`** — When the resolver has been closed.

Use this when a missing match should be treated as a pipeline error rather than handled inline.

---

### `bulk(*, values, to=UNSET, on_missing=UNSET, output="series", domain=None, context=None, from_system=None, not_found="null", fill_value=None, on_error="raise", on_ambiguous="null", crosswalk=None, min_tier=None, prefer_types=UNSET, timeout=None)`

Resolves a collection of values.

**Parameters**

- **`values`** — Input collection: `pd.Series`, `pl.Series`, `numpy.ndarray`, `list`, or `tuple`. Required.
- **`to`** — Explicit pivot target. `UNSET` (omitted) activates the resolver's configured `default_to` spec when set. `None` forces a raw `BulkResult`. A scalar code or attribute name returns the native shape directly, and so does a list of names, which is a fallback chain.
- **`on_missing`** (`"raise" | "null" | "auto" | UNSET`, default: `UNSET`) — Miss policy override for the output spec. `UNSET` inherits the spec's configured `on_missing` policy. `"raise"` aborts the batch on the first resolved-but-missing entity; `"null"` returns `None` per row silently; `"auto"` returns `None` with a `UserWarning`. Applies to the default output chain and to `to=`.
- **`output`** (`"series" | "record" | "frame"`, default: `"series"`) — Output shape when `to=None`. Ignored when `to=` is a scalar.
- **`domain`** — Optional domain filter.
- **`context`** (`ResolutionContext | dict | None`) — Resolution hints, broadcast to every row. Dict shorthand keys: `country` (ISO alpha-2/alpha-3 or a country name), `entity_types`, `parent_ids`, `languages`, `attributes`, `as_of`. Dict values may be a `pd.Series` or `pl.Series` for per-row context. Each distinct parent and entity type is checked once for a call. A parent name that several groups share raises `AmbiguousGroupError` in any row, whatever `on_error` is, and a parent or type that nothing loaded has gives a `UserWarning`. Unknown keys raise `UnknownContextKeyError`.
- **`from_system`** — Force code-system interpretation for all inputs.
- **`not_found`** (`"null" | "raise"`, default: `"null"`) — What to do when a value has no match. `"null"` → `None`. `"raise"` → `ResolutionError`. Any other value raises `ValueError`.
- **`fill_value`** (`str | None`, default: `None`) — String to write in rows without a match. Cannot be combined with `not_found="raise"`.
- **`on_error`** (`"raise" | "null" | "keep"`, default: `"raise"`) — Raise for a failed row, return `None`, or keep the original input value. Diagnostic results report `error` for these rows. Configuration errors always raise. A valid input with no match follows `not_found` and `fill_value`.
- **`on_ambiguous`** (`"null" | "raise" | "best"`, default: `"null"`) — What to do on ambiguous inputs. `"best"` requires a ranked candidate and raises for an unranked exact-code tie. `BulkResult.source` retains the raw ambiguity for review.
- **`crosswalk`** (`Crosswalk | None`, default: `None`) — Reviewed mappings that bypass resolution. Not supported together with per-row context.
- **`min_tier`**, **`prefer_types`** — Same as `resolve()`, applied to every row before `on_ambiguous`. A row below `min_tier` follows `not_found` and `fill_value`. Entries in `crosswalk` are not checked.
- **`timeout`** (`float | None`, default: `None`) — Soft time budget in seconds, shared by all rows. Must be positive if set. Rows not reached in time are errors with the reason `timeout` and follow `on_error`, so the default raises `ResolutionError`. Rows finished in time, repeats of them and `crosswalk` entries are kept. Custom matchers are asked about all rows first, so if the budget ends during those calls no row is matched. `None` gives each row the resolver's `default_timeout`, if set.

**Returns** — Native shape (e.g. `pd.Series`) when `to=` is given or a `default_to` spec is active; `BulkResult` otherwise.

Identical inputs are deduplicated automatically — each unique value is resolved once.

**Example**

```python
import pandas as pd

# pd.Series(["DEU", "FRA", "NGA", None])
r.bulk(
    values=pd.Series(["Germany", "France", "Nigeria", "zzznotacountry"]),
    to="iso3",
)
```

---

### `snap(*, query, candidates, max_distance=0.5, to=UNSET, domain=None, context=None, timeout=None)`

Returns the closest match among `candidates`, or `None` when nothing clears the threshold.

**Parameters**

- **`query`** (`str`) — The string to match. Required.
- **`candidates`** (`list[str]`) — Entity IDs or free-text labels to match against. Required.
- **`max_distance`** (`float`, default: `0.5`) — Confidence floor. Results below this return `None`. Up to `0.5`, an inexact match is accepted when the query equals one of the candidate's own names. Otherwise it is rejected when the query exactly names an entity outside `candidates`, or when it neither resembles the candidate's name nor leads to it in an unrestricted search. Pass a larger value to accept a looser match, such as one shared word.
- **`to`** — Optional pivot (same semantics as `resolve()`, for one name).
- **`domain`**, **`context`** — Optional filters.
- **`timeout`** (`float | None`, default: `None`) — Time budget in seconds for the whole call, including the candidate labels and the context. Must be positive if set. `None` gives each label, and a country name in `context`, the resolver's `default_timeout`, if set. The search itself then has no limit.

**Returns** — The matching candidate (entity ID or pivoted form), or `None`.

**Raises** — `OutputMissingError` when the matched entity has no value for `to`, and `ResolutionError` when `timeout` runs out or the lookup of a candidate label fails.

**Example**

```python
# "country/DEU"
r.snap(
    query="Allemagne",
    candidates=["country/DEU", "country/FRA", "country/AUT"],
)
```

!!! warning "Heads up"
    `snap` matches the query against each candidate by resolving both sides, so candidate strings must be resolvable. Entity IDs (`"country/DEU"`) work reliably. Free-text labels work when they resolve without ambiguity.

---

### `warm()` { #resolverwarm }

```python
r.warm() -> None
```

Build all lazily-constructed indexes now and block until they are ready. Idempotent — calling it again when indexes are already built returns immediately. Thread-safe.

By default, `Resolver` construction starts a background daemon thread that pre-builds the SymSpell typo index and the list of accented place names (see the `warm=` [shared option](#shared-options)). Call `warm()` when you need the resolver to be fully ready before processing begins — for example, in server startup or before a batch pipeline runs.

```python
from resolvekit import Resolver

r = Resolver.auto()
r.warm()            # block here until all indexes are ready
r.resolve("France")   # no index-build latency
```

To warm the active resolver, use [`rk.warm()`](api.md#warm).

---

### `suggest(prefix, *, top_k=10, domain=None, entity_type=None, to=None, fuzzy="auto", timeout=None)` { #resolversuggest }

Returns a ranked typeahead suggestion list for `prefix`. Built for per-keystroke autocomplete: it bypasses the resolve pipeline and the query cache, never raises a thresholded verdict, and returns `[]` for empty, whitespace-only, or below-floor prefixes. A module-level `rk.suggest()` wrapper is also available — see [`rk.suggest`](api.md#suggest).

**Parameters**

- **`prefix`** (`str`) — Partial query string. Truncated to the resolver's max query length before normalization. Required.
- **`top_k`** (`int`, default: `10`) — Maximum suggestions to return. Clamped to `[1, 100]`.
- **`domain`** (`str | list[str] | None`, default: `None`) — Pack filter by simple domain name (`"geo"`, `"org"`). A dotted value like `"geo.country"` raises `ValueError` — pass it via `entity_type=` instead.
- **`entity_type`** (`str | list[str] | None`, default: `None`) — Entity-type prefix filter (`"geo.country"`, `["geo.country", "geo.region"]`).
- **`to`** (`str | list[str] | None`, default: `None`) — Output code system or name variant for the `display` field (`"iso3"`, `"name:fr"`), or a list of them as a fallback chain. Unlike in `resolve(to=...)` and [`Resolver.to()`](#resolver-to), attribute names from the loaded data are not accepted. Overrides any configured `default_to` for this call. `None` renders `display` with `default_to`, or from the `canonical_name` when the resolver has none. Output misses are coerced to `None` (`on_missing="null"`) and never raised, even on a resolver built with `on_missing="raise"`.
- **`fuzzy`** (`"auto" | "always" | "never"`, default: `"auto"`) — Fuzzy-matching policy. `"auto"` runs fuzzy on tiers with at most 25,000 eligible names, excluding the denylisted `geo.city` and `geo.admin2`–`geo.admin5` (those still get exact/prefix matching). `"always"` forces fuzzy regardless of the gate. `"never"` does prefix/infix only.
- **`timeout`** (`float | None`, default: `None`) — Per-call time budget in seconds. Exceeding it returns partial results rather than raising, and `0` returns `[]`. `None` = the resolver's `default_timeout`, if set. Negative, infinite and NaN values raise `ValueError`.

**Returns** — `list[SuggestionResult]`, sorted best-first (see [`SuggestionResult`](api.md#suggestionresult)), length at most `top_k`. Never a verdict; an empty list means no suggestions.

**Raises**

- **`ValueError`** — When `domain` contains a dotted name, or `to=` names an unknown code system or an attribute from the loaded data (an `UnknownOutputError`, which subclasses `ValueError`).
- **`TypeError`** — When `context=` is passed. Narrow the suggestions with `domain` or `entity_type`.
- **`RuntimeError`** — When the resolver has been closed.

**Example**

```python
from resolvekit import Resolver

r = Resolver.lite()

# Prefix match, ranked best-first:
for s in r.suggest("unit", top_k=3):
    print(s.canonical_name, s.entity_id, s.match_class.value)
# United States   country/USA   exact_prefix
# Mexico          country/MEX   exact_prefix
# United Kingdom  country/GBR   exact_prefix

# Typo-tolerant under fuzzy="auto":
for s in r.suggest("germny", top_k=2):
    print(s.canonical_name, s.match_class.value, s.fuzzy_score)
# Germany   fuzzy   83.33333333333334
# Greece    fuzzy   80.0

# Filter to countries and render display as ISO-3:
for s in r.suggest("united", top_k=3, entity_type="geo.country", to="iso3"):
    print(s.display, s.highlight_ranges)
# USA   []
# MEX   []
# GBR   []
```

!!! note
    `suggest()` ranks by a cascade — `match_class`, then whole-name matches (the query equals the name in full, so typing an acronym like `"EU"` or `"NATO"` surfaces that entity first), then typo count, then prominence (where the tier carries it), then name length. `SuggestionResult.ranking_quality` reports `"ranked"` for tiers with prominence data — `geo.country` and the region tiers (`geo.subregion`, `geo.region`, `geo.continental_union`); continents, organizations, and the admin/city tiers are `"unranked"` (match-class + alphabetical order). See [`SuggestionResult`](api.md#suggestionresult) and [`MatchClass`](api.md#matchclass).

!!! warning "Heads up"
    `highlight_ranges` offsets are Unicode **code-point** offsets into `display`, not UTF-16. JavaScript strings are UTF-16; convert before slicing in the browser, or a span past a non-BMP character lands wrong. Fuzzy matches and alias-only matches return an empty `highlight_ranges`.

See [How to build typeahead autocomplete](../how-to/build-typeahead-autocomplete.md) for end-to-end recipes.

---

### `entity(text_or_id=None, *, iso2=None, iso3=None, dcid=None, alpha_2=None, alpha_3=None, numeric=None, domain=None, **code_kwargs)`

Looks up a fully hydrated `EntityRecord` by text, entity ID, or code.

Resolution order: (1) code kwarg if provided, (2) entity ID if `text_or_id` looks like `"domain/Value"`, (3) free-text resolution. `domain=` limits all three to the domains you name. When two domains hold the same entity ID, pass it to select one.

**Returns** — `EntityRecord | None`.

**Raises**

- **`ValueError`** — When more than one code-system kwarg is provided, or both `text_or_id` and a code kwarg.
- **`UnknownCodeSystemError`** — When no loaded pack has the code system of the kwarg. A code that matches nothing returns `None`.
- **`UnknownDomainError`** — When `domain` names a domain that is not loaded.
- **`AmbiguousResolutionError`** — When the lookup matches multiple entities.
- **`RuntimeError`** — When the resolver has been closed.

**Example**

```python
r.entity("France")            # by name
r.entity("country/FRA")       # by entity ID
r.entity(iso2="DE")           # by ISO 3166-1 alpha-2
r.entity(wikidata="Q30")      # by any code system
```

---

### `names(*, domain=None)` { #resolvernames }

Iterates over the stored names, as written, with their entity IDs. Use it to [build an index of names](../how-to/match-with-your-own-function.md#suggest-matches-from-embeddings) for a custom matcher. An entity has one pair for each of its names. The order is not specified, and a pair can occur more than once.

**Parameters**

- **`domain`** (`str | list[str] | None`, default: `None`) — Restrict the names to these domains, in any routing mode. `None` covers every loaded domain.

**Returns** — `Iterator[tuple[str, str]]` of `(name, entity_id)`. Read it before closing the resolver.

**Raises**

- **`UnknownDomainError`** — When `domain` names a domain that is not loaded.
- **`RuntimeError`** — When the resolver has been closed.

**Example**

```python
from resolvekit import Resolver

with Resolver.from_records(
    [{"key": "A17", "name": "Aster Marine"}], id="key", name="name"
) as r:
    print(list(r.names()))  # [('Aster Marine', 'custom/A17')]
```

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

These methods also raise `RuntimeError` when the resolver has been closed. Published groups are available in every resolver. `Group.countries()`, and names in `contains()` and `group_of()`, need a module that has countries, such as `geo.countries`.

---

### `related(entity_or_id, *, relation=None, as_of=None, to=None)`

Follow an entity's relation edges and return the resolved target entities, deduped, in edge order. The published groups of a country are not edges. List them with `groups(member="Germany")`.

**Parameters**

- **`entity_or_id`** (`str | EntityRecord`) — The entity whose relations to traverse. An `EntityRecord` is used directly. A string is matched by exact entity ID (e.g. `"country/DEU"` or `"AfricanDevelopmentBank"`) then by exact name or alias, with no fuzzy matching. Names ignore case and follow each pack's normalization, so any stored name is accepted. A name or ID that several entities own raises `AmbiguousResolutionError`. Pass an `EntityRecord` to select one.
- **`relation`** (`str | None`, default: `None`) — Filter to a specific edge type (`"contained_in"`, `"member_of"`, `"subsidiary_of"`, `"succeeded_by"`, `"shares_code:<system>"`). `None` follows all edge types.
- **`as_of`** (`date | None`, default: `None`) — Hard point-in-time filter: only include edges whose validity window `[valid_from, valid_until)` contains this date. `None` returns all edges regardless of time.
- **`to`** (`str | None`, default: `None`) — Pivot each resolved entity to a code or attribute (e.g. `"iso3"`, `"name"`). Must be a scalar pivot; passing a list-valued system like `"aliases"` raises `UnknownCodeSystemError`. When set the return type changes to `list[str | None]`.

**Returns** — `list[EntityRecord]` when `to=None`; `list[str | None]` when `to=` is set. Edges whose `target_id` cannot be resolved are omitted. Duplicates are deduplicated by resolved entity ID, preserving first-seen edge order.

**Raises**

- **`EntityNotFoundError`** — String `entity_or_id` matches no entity.
- **`AmbiguousResolutionError`** — String `entity_or_id` matches more than one entity by exact name.
- **`UnknownCodeSystemError`** — `to=` names an unknown or non-scalar system.
- **`RuntimeError`** — When the resolver has been closed.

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

Walk the containment graph and return entities geographically contained in `container`. A territory is within its sovereign's country, but it does not inherit that country's regions, unions or statistical groups. Guam is within the United States and Micronesia. It is not within Northern America. `within("EU", entity_type="geo.country")` returns the 27 member states. The container itself is not in the result.

**Parameters**

- **`container`** (`str | EntityRecord | Group`) — The region or group to walk. A string is matched by exact entity ID, then by exact name or alias, with no fuzzy matching. A group, published or from your own data, contains its members, the entities with a `contained_in` link to it, and the places inside both. Give its ID, its name or a [`Group`](api.md#group). The name of a region follows [the rule below](#what-the-name-of-a-region-means). An area that a `contained_in` link puts a group in does not contain the group's members. Add a link for each country instead.
- **`entity_type`** (`str | list[str] | None`, default: `None`) — Filter the **output** to this entity type only. Intermediate nodes are still traversed regardless of their type. Pass `"geo.country"` to collect countries, `"geo.subregion"` for UN M.49 sub-regions. `None` returns all descendant types.
- **`recursive`** (`bool`, default: `True`) — When `True`, traverses the full containment subtree. When `False`, returns only direct children.
- **`max_depth`** (`int | None`, default: `None`) — Cap traversal depth. `None` means no limit.
- **`as_of`** (`date | numpy.datetime64 | str | None`, default: `None`) — Hard point-in-time filter on containment edges. `None` means today, as in `group()`, so dissolved states such as Czechoslovakia appear only when you pass an earlier date. The members of a group are those on this date, so `within("EU", entity_type="geo.country", as_of="2018-01-01")` returns 28 countries. A `Group` keeps its own date when `as_of` is `None`.
- **`to`** (`str | None`, default: `None`) — Pivot each result to a scalar code or attribute (e.g. `"iso3"`, `"name"`). When set, the return type changes to `list[str | None]`.

**Returns** — `list[EntityRecord]` when `to=None`; `list[str | None]` when `to=` is set.

**Raises**

- **`EntityNotFoundError`** — `container` matches no entity.
- **`AmbiguousResolutionError`** — `container` matches more than one entity by exact name.
- **`AmbiguousGroupError`** — `container` is a name that several groups have, and no region with that name has any of their members.
- **`GroupCoverageError`** — `container` is a group whose published list does not go back to `as_of`.
- **`UnknownCodeSystemError`** — `to=` names an unknown or non-scalar system.
- **`RuntimeError`** — When the resolver has been closed.

A group whose source does not allow every use gives a [`GroupTermsWarning`](api.md#grouptermswarning).

#### What the name of a region means

The name of a region means the group that [`group()`](api.md#group) opens. The ID of a region means the entity with that ID and the places linked to it.

- If the region in the data has every member of the group, `within()` uses the region. The region also has the places that the publisher leaves out, such as Kosovo in Europe, and takes dates before the published list.
- Otherwise `within()` uses the members of the group. `within("North America")` has 41 countries, and `within("wikidataId/Q49")` has the 5 of Northern America.
- If several publishers use the name for different countries, `within()` uses the one region with that name that has any of them, such as the UN's Southern Asia for "South Asia". If there is none, it raises `AmbiguousGroupError`, as for `"MENA"`. Pass a `Group` to choose.
- A name in your own data means your record, before any region or group, if a `contained_in` or `member_of` link in your data points to that record. A record with nothing linked to it leaves its name to the region or the group.
- The name of a country means the country. `within("America")` lists the places in the United States. `parent_ids` needs the ID of a country, such as `country/USA`.

!!! note
    `geo.region` means **statistical aggregates** (LDCs, SIDS, development groups). `geo.subregion` means **UN M.49 geographic sub-regions** (Western Africa, Western Europe, …) with IDs like `m49/155`. These are distinct types; query them with the correct `entity_type=` string.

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
- **`relation`** (`str | None`, default: `None`) — Restrict to a specific edge type. `None` returns all types.

**Returns** — `list[dict[str, object]]`. Each dict has keys `"relation_type"`, `"target_id"`, `"valid_from"`, `"valid_until"`.

**Raises** — `EntityNotFoundError`, `AmbiguousResolutionError`, `RuntimeError` (same conditions as `related()`).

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

### `resolve_explained(text, *, domain=None, context=None, verbosity="standard", timeout=None)`

Resolves with full tracing and returns an `ExplainedResolution`. Backs `result.explain()`.

**Parameters**

- **`verbosity`** (`"minimal" | "standard" | "full"`, default: `"standard"`) — Detail level for the explanation.

**Returns** — `ExplainedResolution` with a `.result` attribute (a `ResolutionResult`) and a scorecard.

Prefer calling `result.explain()` on a `ResolutionResult` you already have over calling this directly.

---

### `resolve_detailed(text, *, domain=None, context=None, timeout=None)`

Resolves and returns a raw `PipelineResult` instead of a `ResolutionResult`.

**Returns** — `PipelineResult` with `.result`, `.candidates`, and `.pack_id`. Use when you need the unfiltered candidate list or pack-level metadata.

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
r.info.data_version         # "2026.12"
r.info.resolvekit_version   # "0.1.3"
r.info.domains              # ("geo", "org")
r.info.routing_mode         # "auto"
r.info.closed               # False
r.info.cache                # CacheInfo(hits=..., misses=..., maxsize=1024, currsize=...)
```

---

### `diagnostics`

Debugging namespace. Not for production resolution.

**`diagnostics.inspect(text, *, domain=None)`** — Returns an `InspectionReport` showing exact code matches, exact name matches, and top-5 fuzzy candidates, unfiltered by the confidence threshold. Code matches are ordered by the name of the code system, and each entity is listed once. Useful when a query resolves unexpectedly.

**`diagnostics.search(text, *, top_k=10, domain=None, context=None)`** — Runs the full pipeline without the decision step. Returns a `list[CandidateSummary]`, bypassing the cache. With one pack, the list is ordered by confidence. Across packs, it is ordered by match tier, then confidence.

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

`frozenset[str]` — All entity type prefixes declared by the loaded packs.

---

## Next

[Module-level API](api.md) — The convenience functions (`rk.resolve`, `rk.bulk`, `rk.entity`, etc.) that use the active resolver. Prefer these in notebooks and one-off scripts.

[Offline-first and data packs](../explanation/offline-and-data-packs.md) — Why resolution is local-only, how bundled and remote modules differ, and how to control the install footprint.
