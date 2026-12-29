# Rebuild a resolver from a recipe

Use `ResolverSpec` to save how to select data and configure matching. Reopening a recipe applies those settings to the data available when it opens. Use [a snapshot bundle](deploy-a-resolver.md) to deploy a verified version of the data and matching plan.

```python
from pathlib import Path

from resolvekit import Resolver, ResolverSpec
from resolvekit.capabilities import ExactMatching

spec = ResolverSpec(
    module_ids=["geo.countries"],
    capabilities=[ExactMatching()],
    default_to="iso3",
)
recipe_path = Path("countries.json")
recipe_path.write_text(spec.model_dump_json(indent=2), encoding="utf-8")

resolver = Resolver.from_spec(ResolverSpec.model_validate_json(recipe_path.read_bytes()))
print(resolver.resolve("France"))  # FRA
resolver.close()
```

Pass exactly one of `module_ids`, `datapack_paths`, or `records` to infer the source. Use `source="auto"` for local discovery or `source="lite"` for the curated set. The lite source also accepts `module_ids`. Explicit `"modules"` and `"datapacks"` sources accept their corresponding selector. Relative pack paths are interpreted from the process working directory.

In Python, selectors take lists or tuples and are stored as tuples. JSON uses arrays and needs an explicit `source`. `ResolverSpec.model_json_schema()` describes the wire format. Pass runtime options such as a custom normalizer or trace sink to `Resolver.from_spec()` in Python.

Saved recipes carry a format `version`, which is 1. A recipe that omits it is read as version 1, and any other version is refused. Capabilities are saved by type, with their settings. `DefaultMatching()` keeps the default selection symbolic so it can be applied when rebuilding. To set a threshold, pass `capabilities=[DefaultMatching(), ConfidenceThreshold(0.85)]`.

A recipe also stores the texts that never match in `resolve()`, `bulk()`, `parse()` and `parse_bulk()`. `snap()` skips a candidate given as such a text. A text of more than 20 characters is never blocked. Set them with `sentinel_blocklist=SentinelBlocklist(extra={"missing", "see note"})`, or pass `None` to block nothing. `parse()` and `parse_bulk()` apply the default blocklist as well, also with `None`. JSON holds the full list of blocked texts, or `null`. A recipe without the field opens with the default blocklist of the installed version.

## Rebind named tables

Use `RecordSource` to name a base input and `Overlay` to name each update table. Every overlay links against the preceding catalogue. ResolveKit binds matching capabilities and output fields once, after applying the last overlay. A default output can therefore use a code system added by an overlay. Overlays require one selected domain, so filter a multi-domain base to one domain in the recipe.

```python
from resolvekit import Resolver, ResolverSpec
from resolvekit.specs import Overlay, RecordSource

spec = ResolverSpec(
    records=RecordSource(
        "companies", id="key", name="name", namespace="company", codes=["reg"]
    ),
    overlays=[Overlay("updates", link_on=["reg"], add_aliases=["nickname"])],
)

companies = [{"key": "0017", "name": "Lunar Supply", "reg": "R17"}]
updates = [{"reg": "R17", "nickname": "Bluebird"}]
resolver = Resolver.from_spec(
    spec, inputs={"companies": companies, "updates": updates}
)

print(resolver.resolve_id("Bluebird"))  # company/0017
resolver.close()
```

`codes` and `add_codes` also take a `{"system": "column"}` mapping, and `Overlay` takes the `columns` mapping of `augment()`. They mean what they do in [`from_records()` and `augment()`](bring-your-own-data.md#augment-parameters):

```python
RecordSource("companies", name="name", codes={"reg": "registry_no"})
Overlay("updates", link_on=["reg"], columns={"reg": "old_no"}, add_codes={"sku": "new_sku"})
```

Bind exactly the declared input names. Tables can come from lists of records, CSV or JSON files, or pandas or Polars DataFrames. All explicitly named columns must exist, and every row must have a value when an ID column is declared. Without `id`, entity IDs follow the row order, so a saved ID can point to another entity after the table changes, and opening the recipe warns. The keys of a keyed table (a dict or JSON object of records) serve as IDs. Use `Column("category")` for an entity type read from a column or `EntityType("supplier")` for a fixed value. Import both from `resolvekit.specs`.

For interactive builds, call [`Resolver.from_records()` or `resolver.augment()`](bring-your-own-data.md) directly. Legacy `from_records()` calls warn if an explicitly requested alias column is missing or a declared ID is missing or null. During migration, these calls keep their existing lookup behavior.

### Check the links

Opening a recipe warns when no row of an overlay table links to the catalogue or becomes a new entity. The warning names the input and gives its row counts. Pass `return_report=True` to get the counts for every overlay:

```python
reports = Resolver.from_spec(
    spec,
    inputs={"companies": companies, "updates": updates},
    return_report=True,
)
report = reports["updates"]
print(report.linked, report.minted, report.skipped, report.ambiguous)  # 1 0 0 0
report.resolver.close()
```

The result maps each overlay's input name to an `AugmentResult`. `minted` counts the rows that became new entities. The four counts add up to the number of rows. Every report holds the same resolver, so close it once. A recipe without overlays has no links to report, and `return_report=True` raises `ValueError`.
