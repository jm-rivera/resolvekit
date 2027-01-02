# Contributing

Issues and pull requests are welcome. Open an issue before starting a large change. Report security problems through the [security policy](.github/SECURITY.md).

## Set up

You need [uv](https://docs.astral.sh/uv/) and Python 3.12 or later.

```bash
uv sync --all-groups --all-extras
uv run pre-commit install
```

To read the docs as they will be published, build them into `site/`:

```bash
uvx --with mkdocstrings-python zensical build --strict
```

## Design principles

| Principle | Consequence |
| --- | --- |
| One representation per concept | Each behaviour is configured in one way. There are no parallel string, boolean and object forms. |
| Defaults are ordinary compositions | Users can inspect, change and extend the defaults, because they are built from public parts. |
| Composition over configuration | Behaviour lives in small objects that can be understood and combined separately. New behaviour is a new object before it is a new option. |
| Progressive disclosure | Common tasks need no setup. Advanced use adds more objects to the same model. |
| Built-ins use the extension interface | Custom components can do what built-in ones do, in every domain. |
| Explicit ownership | Capabilities describe behaviour. The resolver owns connections, caches and files, and the caller that opens a resolver closes it. |
| Compile once | Options are validated and compiled when the resolver opens. Queries do not read configuration. |
| Inspectable behaviour | The profile shows every setting in effect, and `result.explain()` shows why a name matched. |
| Comparable behaviour | Any two resolvers can be compared on the same cases with `resolvekit.evals`. |

Existing code does not meet all of these. New code should.

### Matching

- Return no match when the evidence is weak, and include the closest candidates in the result.
- Score inexact matches below exact ones, and label spelling corrections.
- Do not describe `score` as a probability. It has not been validated as one.
- Test every matching change on names that should match and names that should not.

### Implementation

- Remove a feature only if it duplicates another or gives wrong results.
- Leave out checks for errors that Python or Pydantic already reports clearly.
- Add an extension point only for a specific use case.
- Avoid registration calls, `hasattr` checks, and logic that depends on parts of a string name.
- Fix the cause of a bug, including when that means changing the design.
- Look in `_core/util/` and `_shared/` before writing a helper.

## Code style

Ruff handles formatting, import order and older syntax. These rules cover the rest.

- Write functions by default. Use a class for state, a lifecycle or interchangeable implementations.
- Prefer composition to inheritance, and `Protocol` to abstract base classes that share no code.
- Keep file, network and database access out of the matching logic.
- Make arguments keyword-only after the first one or two. Do not accept `**kwargs` in public functions.
- Add types to every public signature. Avoid `Any` and `cast` there.
- Use Pydantic for data that is saved or loaded, and dataclasses for internal data.
- Let exceptions propagate unless you can add information. Catch specific exceptions.
- Return early instead of nesting.
- Write Google-style docstrings for public names.
- Give the reason next to every `# noqa` and `# type: ignore`.
- Delete unused code. Do not comment it out.

## Layout

The package is `src/resolvekit/`. Imports under `if TYPE_CHECKING:` are exempt from the import rules below.

| Part | Holds | Must not |
| --- | --- | --- |
| `__init__.py`, `_convenience.py`, dataframe accessors | module-level functions over the default resolver | decide a match |
| `evals/` | labelled cases, reports and release checks | be imported by the rest of the package |
| `_core/api/` | `Resolver`, opening data, bulk, review and output | hold the rules of one domain |
| `capabilities/` | matching declarations and their compiled plan | open data |
| `_packs/` | the rules for one domain (`geo`, `org`, `custom`) | import another pack or `_core/api/` |
| `_shared/` | stages and builders used by several packs | import a pack |
| `_core/engine/` | the pipeline, merging across domains and the decision | import a pack or `_core/api/` |
| `_core/matching/` | the index of names, and which record a text names | query a store, or import a pack or `_core/engine/` |
| `_core/groups/` | country groups as their publishers define them | import a pack or `_core/api/` |
| `_core/store/` | reading entities from SQLite | score or decide |
| `_core/model/` | results, entities, evidence and the cells of review files | query a store |
| `calibration/` | fitting a curve that turns scores into probabilities | import `_core/api/` |
| `builder/` | tools that build the data packs | be imported by any other part |

## Data

Packs in `src/resolvekit/_data/` are generated. To change one, edit the source data or the build script, rebuild, and run `scripts.release.verify_bundled_data`. Cite the source of each new code, name or relation next to it.

To add or correct a country's name, edit `src/resolvekit/builder/data/formal_names.yaml`. A name that you delete there stays in the pack, so move a wrong name to `removed_names`, under its language. List a formal or former name under `whole_names`, which match only as a whole. To add or correct a code, edit `COUNTRY_CODES` in `src/resolvekit/builder/pipeline/enrich.py`. Then update the pack:

```bash
uv run python -m scripts.data_maintenance.refresh_country_names src/resolvekit/_data/geo/countries
uv run python -m scripts.release.sync_manifest
uv run python -m scripts.data_maintenance.build_optional_phrases
uv run python -m scripts.data_maintenance.build_other_meanings
uv run python -m scripts.build.build_name_indexes
uv run python -m scripts.release.verify_bundled_data
```

To set the name that `name:<lang>` gives for a country, list it under `shown_names`.

Names of UN regions, and the country that an area such as Scotland belongs to, are in `src/resolvekit/builder/data/regions.yaml`. For these, run `uv run python -m scripts.data_maintenance.refresh_regions src/resolvekit/_data/geo/regions` in place of `refresh_country_names`. It finds unknown IDs and codes, and does not find a name that another region has.

If nothing changed in those files, the commands change nothing. Run `sync_manifest` before the scripts below it: until then, resolvekit reads the names of a rebuilt pack as the user's own, and `build_other_meanings` leaves out words that it should list. `build_other_meanings` takes a few minutes and prints new words to decide in `scripts/data_maintenance/snapshots/other_meanings_review.json`. `build_name_indexes` writes the indexes of names that come with the package. Run it after any change to the packs, to `knowledge.json` or to the code that splits and files names. With `--cldr`, the first one also adds the names of the pinned CLDR version and marks the preferred name of each language.

Names of organizations and groups are in English, French and Spanish. To add one, edit `organization_names.yaml` or `institutions.yaml` in the same folder, and run `scripts.build.build_organizations` in place of `refresh_country_names` and `build_optional_phrases`. A name that you change or delete there stays in the pack, because the build starts from the packs. To take out a name that your branch added, restore `src/resolvekit/_data/` from git and build again. List a wrong name of an OECD agency under `drop_names` in `oecd_curation.yaml`. A new company also needs its country in `company_countries.yaml`. The build also applies `retired_ids.json`, described in [data-releases.md](data-releases.md).

`src/resolvekit/_core/matching/data/national_names.json` sorts names of national agencies that hold no word of their country, or that hold only its name in front. It must have each that begins like the name of a ministry or an office, and can have others. Put a name that other countries give to a body of their own, such as "Ministry of Commerce", under `needs_country`, and any other under `identifies`. Every name of a political party must be in the file too. Edit it by hand.

The other files in `src/resolvekit/_core/matching/data/` say how much a difference between a text and a name counts. `prices.json` and `knowledge.json` are edited by hand. `scripts.data_maintenance.build_word_statistics` writes `letters.json` and `town_words.bin` after a rebuild of the large geographic packs. `scripts.data_maintenance.build_known_names` writes `known_names.bin`, the surnames and companies that are no misspellings. Run `scripts.benchmark.compare_matching` after a change to any of them. A change to `knowledge.json` also needs new index files of the large packs, which `scripts.data_maintenance.replay_remote` writes.

`scripts.data_maintenance.build_ordinary_words` writes `src/resolvekit/_packs/geo/ordinary_words.json`, the names of places that `parse()` reads as words. Run it after a rebuild of the large geographic packs too.

These checks find mistakes:

| Check | Finds |
| --- | --- |
| `refresh_country_names`, `build_organizations`, and `compile_groups` | mistakes in the source files: a repeated key, an unknown language code or ID, text where a list belongs, a name that another record of the domain has. They print a line for each and write nothing. |
| `verify_bundled_data` | packs that do not match the manifest or that resolvekit cannot read, indexes of names and group files that are out of date, names and codes that two records have and `shared_names.yaml` does not list, and names of ministries, offices and parties that `national_names.json` does not sort. It does not check that a name is right. |
| `uv run pytest -n auto --benchmark-disable` | names that change the answers to other queries. Run the full suite after a change to the data. |

Languages are ISO 639 codes, such as `fr`. If several records have one name or code, list it in `src/resolvekit/builder/data/shared_names.yaml`. Any other name or code that two records of the default modules have is a mistake, also if only the accents or the punctuation differ. Agencies of different donors can have one name, such as "Ministry of Finance". `refresh_country_names` and `build_organizations` print the names that they added and removed. Copy those to the pull request.

Country groups are in `src/resolvekit/builder/data/groups/`, one file per published list. `uv run python -m scripts.data_maintenance.refresh_groups` reads the official sources again, and with `--check` it prints the lists that are due for a check. Edit a list kept by hand in its file, then run `scripts.build.compile_groups`, which also writes `docs/reference/country-groups.md`. The [guide to the list files](src/resolvekit/builder/data/groups/README.md) has the fields and the steps.

Data releases are separate from package releases, and each package version downloads the data release it is pinned to. Do not rename or change published assets. Released versions must be able to read the metadata. The steps are in [data-releases.md](data-releases.md).

## Saved files

Recipes, bundles, datasets, evaluation reports and data packs are read by later versions of the package.

- Give a new field a default that keeps the behaviour of files without it. Do not change a default later.
- Raise the format version when a field is removed or changes meaning, and keep a reader for each released version. For data packs, raise the major version of `ENTITY_SCHEMA_VERSION`.
- `tests/fixtures/saved/` has one file of each format. Keep the files that a released version wrote, and add a new one beside them. A format that no release has written can change in place. Rewrite its files with `uv run python -m tests.fixtures.saved.write`.

## Before you open a pull request

```bash
uv run ruff format --check .
uv run ruff check .
uv run ty check
uv run pytest -n auto --benchmark-disable
```

For changes to matching, scoring, parsing, suggestions or data, also run:

```bash
uv run python -m scripts.benchmark.compare_matching
uv run python -m benchmarks.parse
uv run python -m scripts.benchmark.check_parse_eval_gate
uv run python -m scripts.benchmark.check_autocomplete_eval_gate
uv run python -m scripts.release.verify_bundled_data
```

The first command answers about 60,000 labelled texts with your branch and with the commit where it left `origin/main`. It takes about a minute and prints what changed. Read the answers that got worse, and name them in the pull request. The [README of the texts](scripts/benchmark/fixtures/matching/README.md) says where the labels come from. Correct a label that is wrong, and add texts for a kind of name that the files lack.

A pull request needs:

- one change, with a title in [Conventional Commits](https://www.conventionalcommits.org/) form, such as `fix(parse): keep offsets in accented text`
- a test for new behaviour, and for a bug fix a test that fails without it
- updated docs, and a `CHANGELOG.md` entry if the change affects users
- for a matching change, the number of names gained and lost, with examples

## Changing the public API

[docs/reference/stability.md](docs/reference/stability.md) lists the public modules. Users import from those, so export there the class of each value that a public call returns or takes.

A name listed there as stable can be removed or renamed only in a major release. A provisional one can change in a minor release. Add a changelog entry and an error that names the replacement. Before adding a public name, check that no existing one covers the need.
