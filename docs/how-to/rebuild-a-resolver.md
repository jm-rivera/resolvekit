# Rebuild a resolver from a recipe

Use `ResolverSpec` to save how to select data and configure matching. Reopening a recipe applies those settings to the data available when it opens. Use [a snapshot bundle](deploy-a-resolver.md) to deploy a verified version of the data and matching plan.

```python
from pathlib import Path

from resolvekit import Resolver, ResolverSpec
from resolvekit.capabilities import ExactMatching
from resolvekit.specs import Modules

spec = ResolverSpec(
    sources=[Modules("geo.countries")],
    capabilities=[ExactMatching()],
)
recipe_path = Path("countries.json")
recipe_path.write_text(spec.model_dump_json(indent=2), encoding="utf-8")

resolver = Resolver.from_spec(ResolverSpec.model_validate_json(recipe_path.read_bytes()))
print(resolver.resolve("France", to="iso3"))  # FRA
resolver.close()
```

`sources` lists the data to load:

| Source | Data |
| --- | --- |
| `Modules()` | The modules that `Resolver.auto()` loads |
| `Modules(["geo.countries", "geo.regions"])` | Installed modules by ID |
| `Datapacks(["packs/projects"])` | Datapack directories. Relative paths start from the working directory |
| `RecordSource("projects", name="title")` | A table that you pass when you open the recipe |

For the data of `Resolver.lite()`, list its modules: `Modules(["geo.countries", "geo.regions", "geo.continents", "geo.continental_unions"])`.

In Python, lists and tuples are stored as tuples. JSON uses arrays, and each source has a `type`: `"modules"`, `"datapacks"` or `"records"`. `ResolverSpec.model_json_schema()` describes the wire format. Pass runtime options such as a custom normalizer or trace sink to `Resolver.from_spec()` in Python.

Saved recipes carry a format `version`, which is 1. A recipe that omits it is read as version 1, and any other version is refused. Capabilities are saved by type, with their settings. `DefaultMatching()` keeps the default selection symbolic so it can be applied when rebuilding.

A recipe also stores the texts that never match in `resolve()`, `bulk()`, `parse()` and `parse_bulk()`. In `snap()`, a candidate given as such a text matches only a query that equals it. Set them with `sentinel_blocklist=SentinelBlocklist(extra={"missing", "see note"})`, or pass `None` to block nothing. JSON holds the full list of blocked texts, or `null`. A recipe without the field opens with the default blocklist of the installed version.

## Combine sources

One resolver can hold installed modules, datapacks and your own tables. This one finds countries and projects, in any call:

```
country/KEN
projects/P1
['projects/P1', 'country/KEN']
```

```python
from resolvekit import Resolver, ResolverSpec
from resolvekit.specs import Modules, RecordSource

spec = ResolverSpec(
    sources=[
        Modules("geo.countries"),
        RecordSource("projects", name="title", id="code", domain="projects"),
    ],
)
projects = [{"code": "P1", "title": "Harbour bridge"}]
with Resolver.from_spec(spec, inputs={"projects": projects}) as resolver:
    print(resolver.resolve_id("Kenya"))
    print(resolver.resolve_id("Harbour bridge"))
    found = resolver.parse("The Harbour bridge in Kenya")
    print([mention.entity_id for mention in found.entities])
```

Each table needs an input name and an entity-ID prefix of its own. The prefix is `namespace=`, or `domain=` if you omit it. Two tables can share a domain when their namespaces differ:

```python
RecordSource("projects", name="title", id="code", domain="projects")
RecordSource("archive", name="title", id="code", domain="projects", namespace="archive")
```

A table with `domain="geo"` or `domain="org"` joins the bundled places or organizations, and uses their matching rules. Opening raises `ModuleConflictError` if two sources of one domain have the same entity ID.

The modules load first, in a fixed order. The other sources follow in the order given.

### Prefer your own records

A name that one of your records shares with a bundled record of another type is ambiguous. To take your record, name its type in `PreferTypes`. The type is the `domain=` of the table, unless you set `entity_type=`:

```
ambiguous
donors/EUI
country/KEN
```

```python
from resolvekit import Resolver, ResolverSpec
from resolvekit.capabilities import PreferTypes
from resolvekit.specs import Modules, RecordSource

sources = [Modules(), RecordSource("donors", name="name", id="code", domain="donors")]
donors = [{"code": "EUI", "name": "European Commission"}]

with Resolver.from_spec(ResolverSpec(sources=sources), inputs={"donors": donors}) as r:
    print(r.resolve("European Commission").status)

spec = ResolverSpec(sources=sources, capabilities=[PreferTypes("donors")])
with Resolver.from_spec(spec, inputs={"donors": donors}) as r:
    print(r.resolve_id("European Commission"))
    print(r.resolve_id("Kenya"))
```

The preference applies to names and codes that match exactly. [Prefer an entity type](configure-matching.md#prefer-an-entity-type) has the rules. For a table with `domain="org"`, give it an `entity_type=` of its own, because `"org"` covers the bundled organizations too.

## Rebind named tables

Use `RecordSource` to name a base table and `Overlay` to name each update table. Every overlay links against the preceding catalogue. ResolveKit binds matching capabilities once, after applying the last overlay. A recipe with overlays needs sources of one domain.

```python
from resolvekit import Resolver, ResolverSpec
from resolvekit.specs import Overlay, RecordSource

spec = ResolverSpec(
    sources=[
        RecordSource(
            "companies", id="key", name="name", namespace="company", codes=["reg"]
        )
    ],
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

Both also take `valid_from` and `valid_until`, the columns with the [dates of the records](bring-your-own-data.md#records-with-dates).

Bind exactly the declared input names. Tables can come from lists of records, CSV or JSON files, or pandas or Polars DataFrames. All explicitly named columns must exist, and every row must have a value when an ID column is declared. Without `id`, entity IDs follow the row order, so a saved ID can point to another entity after the table changes, and opening the recipe warns. The keys of a keyed table (a dict or JSON object of records) serve as IDs. Use `Column("category")` for an entity type read from a column or `EntityType("supplier")` for a fixed value. Import both from `resolvekit.specs`.

For interactive builds, call [`Resolver.from_records()` or `resolver.augment()`](bring-your-own-data.md) directly. A column that you name must exist, or the call raises `ValueError`. Unlike a recipe, `from_records()` accepts a row with a blank ID. It warns, and the entity ID follows the row order.

### Check the links

Opening a recipe warns when no row of an overlay table links to the catalogue or becomes a new entity, or when a row is left out although `on_miss` does not ask for it, such as one whose name two entities have. The warning names the input and gives its row counts. Pass `return_report=True` to get the counts for every overlay:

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
