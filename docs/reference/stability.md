# Stability

What can change between releases, from version 1.0.

## Stable

A name below, its arguments and its documented behaviour can be removed or changed in a way that breaks code only in a major release. The [changelog](https://github.com/jm-rivera/resolvekit/blob/main/CHANGELOG.md) says what to use instead. New names, arguments, fields and warnings can come in any release.

| Import from | Holds |
|---|---|
| `resolvekit` | The [module-level functions](api.md), [`Resolver`](resolver.md), `ResolverSpec`, `Snapshot` and the common result and error classes |
| `resolvekit.types` | The classes of results, records and arguments, for annotations and for your own trace sinks and normalizers |
| `resolvekit.errors` | The error and warning classes |
| `resolvekit.capabilities` | [`Capability`](api.md#capability), its question and answer types, and the declarations of the built-in matching |
| `resolvekit.specs` | The sources and columns of a [recipe](../how-to/rebuild-a-resolver.md) |
| `resolvekit.catalogues` | Extra catalogues, such as [development finance](../how-to/work-offline-and-manage-data-packs.md) |
| `resolvekit.pandas`, `resolvekit.polars` | The dataframe accessors, which `import resolvekit` also adds for a library that is already imported |

The stable names are those in `__all__` of each module, and `SentinelBlocklist`, `default()`, `reset()`, `clear_cache()`, `download_all()` and `__version__` in `resolvekit`. The accessors are `resolvekit` on a pandas or Polars Series and on a Polars expression, with `resolve()`, and on a pandas or Polars DataFrame, with `add_columns()`.

These can change in any release:

- Scores. Compare them only within one result.
- The wording of messages, `repr()` and `explain()` text. To react to an error, use its class or its `code`.
- Pickles. Read one with the version that wrote it. To store a `ResolutionResult`, use its `to_dict()` or `to_json()`.
- The answer to a name, when the data or the matching improves. To keep answers fixed, [deploy a verified bundle](../how-to/deploy-a-resolver.md) with a pinned version of ResolveKit.

An entity ID that is retired keeps working in `entity()`, which returns the record that replaced it.

## Provisional

These modules can change in a minor release. The changelog lists each change.

| Module | Holds |
|---|---|
| `resolvekit.evals` | [Labelled cases and reports](../evaluation.md) |
| `resolvekit.builder` | [Tools that build the data packs](advanced.md) |
| `resolvekit.calibration` | [Tools that fit the scores](advanced.md) |

## Private

Every module, class or function whose name or path has a part that starts with an underscore can change or go in any release, without a changelog entry. This includes `resolvekit._core`, `resolvekit._packs` and `resolvekit._shared`. An error message or `type()` may show such a path. Import the class from one of the modules above.

If you need something that is only in a private module, [open an issue](https://github.com/jm-rivera/resolvekit/issues).
