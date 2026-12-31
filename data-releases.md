# How to cut a data release

Build the data packs, prepare remote-tier assets and stamped
`metadata.json` files, upload a GitHub data release, then merge and tag the
matching package release. End state: `pip install resolvekit` loads the new
bundled data, and remote tiers download from the new release on first use.

## Before you start

- `gh` authenticated against `jm-rivera/resolvekit` (`gh auth status`).
- Working tree clean except for whatever you mean to ship.
- A CalVer in your head: `YYYY.MM` (e.g. `2026.12`). Bump it if you need to
  redo a published version — GitHub release tags are immutable.

!!! info "Why the order matters"
    The release flow has three coupled artefacts: the wheel-shipped data,
    the GitHub release assets, and the per-module `metadata.json` that ties
    them together. Cutting one without the others leaves users with
    metadata pointing at assets that don't exist (or stale assets pointing
    at code that doesn't read them). The step order below is the one that
    doesn't break either consumer.

## Refreshing the source snapshots

Use a separate working tree or build directory for candidate data. The default
public Data Commons graph requires `DATACOMMONS_API_KEY` or `DATA_COMMONS`.
The key is only needed during the build.

GeoNames replaces its files at the same address, and the build reuses a downloaded
copy. Before a release build, delete the cached files, whose names end in
`-alternateNames.zip` and `-countryInfo.txt`, from the pooch cache (`~/.cache/pooch`
on Linux). The build logs the path and the SHA-256 of both files. Record them in the pull request.

Refresh the UN dimension lists and the offline catalogue from a local
[DFO APIs checkout](https://github.com/DevelopmentFinanceObservatory/apis).
The catalogue builder reads the pinned Git revision, including the repository
license. Review the revision when taking a new DFO snapshot. Only the UN
part of these commands uses the network.

```bash
uv run python -m scripts.data_maintenance.refresh_un_geography
uv run python -m scripts.build.build_development_finance_catalogue ../apis
```

Rebuild countries and continents together. Compare entity IDs, names, code
systems and relations with the previous release before accepting a new graph.
The public graph lacks several older providers, political parties and DAC
nodes. Narrow descendant queries can also return more places than wide
requests. Compare each proposed ID with every existing owner. Match local
register codes, names and parent chains before admitting new units. Retain
unmatched older IDs for explicit lookup and record unresolved conflicts.
For December 2026, follow the [inventory replay](scripts/data_maintenance/snapshots/README.md)
to rebuild all six optional packs from the checked October assets. Check
country and admin1 IDs for overlap after moving territories.

After packaging, verify DFO region and group mappings offline. Seven DFO IDs
in the December export are shared across the geographic and DAC classifications.

```bash
uv run python -m scripts.data_maintenance.check_dfo_geography ../apis
```

## Steps

1. **Build the data.**

    Set `DATACOMMONS_API_KEY` for the public Data Commons graph. The public
    instance also accepts `DATA_COMMONS` via the builder. For a different
    graph, set `BuildDataSettings.datacommons_instance`. Use a clean staging
    directory or `scratch=True` to refresh previously completed geo units.

    Review `canonical_placeholder_count` in each pack's quality metrics.
    Entries with only an identifier for a name reduce `names_coverage`.
    A missing English name triggers a lookup of tagged labels. Competing
    translations without a unique English label require review.

    Graph coverage can vary by source and request grouping. Compare stable
    IDs, parent links, aliases and prominence against the previous release
    across all packs before publishing. Investigate missing records directly
    before treating them as deletions.

    ```bash
    uv run python -m scripts.build.build_data
    ```

    Defaults build the geo preset. To change scope (e.g. `ALL`, or a single
    module), edit the `BuildDataSettings(...)` block in
    `scripts/build/build_data.py`. There is no CLI.

    Output lands in `src/resolvekit/_data/{domain}/{module}/`. Each pack
    gets `entities.sqlite`, `metadata.json`, and — when the recipe sets
    `include_symspell=True` — `symspell.dict`. The builder stamps
    `distribution="bundled"`; the release script promotes remote tiers
    later.

    !!! warning "Schema-version changes require rebuilding geo.continents too"
        `build_data.py` does **not** rebuild `geo.continents` — that pack
        is produced by a separate seed-driven script.  If you bumped
        `ENTITY_SCHEMA_VERSION` in `src/resolvekit/_core/datapack.py`, use
        `build_all_bundles()` instead to rebuild all packs in one pass:

        ```python
        from scripts.build.build_data import build_all_bundles
        build_all_bundles()
        ```

        Or run the continents build explicitly after step 1. It writes the seed
        rows only, and `build_organizations` then adds the OECD codes and the
        links to regions. The pack that ships is the output of both:

        ```bash
        uv run python -m scripts.build.build_continents
        uv run python -m scripts.build.build_organizations
        ```

        Skipping this leaves `geo.continents` at the old schema version
        while every other pack carries the new one — a silent mismatch
        that only surfaces as a logged warning (minor bump) or a hard
        `IncompatibleVersionError` (major bump) at load time.

    !!! warning "Heads up: targeted rebuilds clobber calibrators"
        `_publish_pack` does an atomic swap of the whole module directory.
        Any file the builder didn't produce in this run (calibrators,
        hand-curated overrides) gets wiped. If you rebuild
        `geo.countries`, restore the calibrator afterwards — see
        [Troubleshooting](#troubleshooting).

    !!! warning "Check suggestions after rebuilding region prominence"
        `enrich_prominence.py` scores a region by the countries it contains,
        relative to the largest record of its type. Records of groups such as
        the WTO and the G77 take their members from the group catalogue, and
        have no countries in the packs published so far. A rebuild makes them
        the largest and lowers the scores of regions such as the Americas.
        Compare what `suggest()` returns for region names before publishing.

    **Rebuild the organization records without a fetch** when only the OECD
    lists, `oecd_curation.yaml`, `institutions.yaml`, `organization_names.yaml`,
    `company_countries.yaml` or `retired_ids.json` changed. A full build includes
    this step. The script writes only the bundled packs whose rows change:

    ```bash
    uv run python -m scripts.build.build_organizations
    uv run python -m scripts.release.sync_manifest
    ```

    **Join two records of one organization, group or country** with a row in
    `src/resolvekit/_core/linking/data/retired_ids.json`. The key is the ID to
    retire and `replacement` is the ID to keep. A donor keeps the ID with its
    OECD donor code. List in `codes` the codes that the kept record has another
    value for. `build_organizations` refuses a row whose replacement is in no pack.
    It prints a note for a row whose ID it finds nowhere: in no pack or source, and
    not as the `dcid` code of the kept record or in `codes`. A record without a
    `dcid` code leaves no trace after the build that retires it, so the note can be
    about a correct row. `check_retention` refuses such a row if the last release had
    neither the record nor the row. The row is correct if a source has the ID. Rows
    are never removed. Join an undated `undata-geo` region
    that repeats a dated country or group, or it answers for dates outside the life
    of the dated record. Take a group's retired ID out of
    `entities` in `builder/data/groups/` and run `scripts.build.compile_groups`.

    To take a new edition of the OECD workbook, download it and run
    `scripts/data_maintenance/refresh_oecd_channels.py` on it first. The
    edition, URL and SHA-256 are recorded in
    `src/resolvekit/builder/data/oecd_channels.yaml`.

    **Check for lost records and names across modules.** Compare the previous
    wheel's unpacked `resolvekit/_data` directory with the completed build.
    Keep the previous remote cache separate from the candidate cache.

    ```bash
    uv run python -m scripts.release.check_retention \
        previous/resolvekit/_data src/resolvekit/_data \
        --before-cache previous/cache --after-build > retention.jsonl
    ```

    Each remote store must be in its pack folder or in the given cache. The
    check accepts a cache filled by `rk.download()` and the flat
    `<cache>/<module_id>/entities.sqlite` layout of earlier releases. Supply
    `--after-cache` if needed.
    Omit `--after-build` when comparing two released wheels. Published
    inputs use their own manifests. A pre-sync build uses the current module
    catalog and staged metadata. Close writers and checkpoint each database
    first. The comparison reads the standalone file shipped in the release.
    Invalid inputs exit with status 2.

    The check verifies SQLite digests and compares stable IDs across modules
    using a temporary SQLite database. It exits with status 1 for findings.
    Review each JSON line for a removed ID, a lost code of a retired record,
    a removed row of the table, a row for an ID that the previous release did not
    have, a name replaced by its ID, a lost normalized
    search key or a missing prominence score. A removed ID needs a row in
    `retired_ids.json`. An ID that stood for no entity, such as a value for
    missing data, goes in `REMOVED_ENTITY_IDS` of
    `src/resolvekit/builder/module_catalog.py` instead. Account for deliberate
    corrections in the PR and fix unintended losses before cutting the release.
    This check does not evaluate ranking changes, new additions, other codes or
    relationship changes.

    With `--bundled-ids` the check looks only at IDs, in the modules that ship
    with the package. CI runs it against the last release on PyPI.

2. **Cut the release.**

    ```bash
    RESOLVEKIT_RELEASE_CALVER=2026.12 RESOLVEKIT_RELEASE_EXECUTE=1 \
        uv run python -m scripts.release.release_data
    ```

    `release_data` prepares files locally; it does not upload a GitHub
    release. For each remote module (`geo.admin1..5`, `geo.cities`) it gzips with a fixed timestamp
    `entities.sqlite` and every entry in `metadata.artifacts`
    (e.g. `symspell.dict`), then writes the per-artifact spec into
    `metadata.remote_artifacts`. For bundled modules it just stamps
    `data_version` and `datapack_id`.

    Every remote pack must have its database and `symspell.dict` in
    `src/resolvekit/_data/geo/`, which step 7 of an earlier release removes and
    step 1 builds again, and `release_data` stops before writing anything if one
    is missing.

    Side effects:

    - `src/resolvekit/_data/{...}/geo-{module}-{artifact}.gz` — the prefixed
      assets that you'll upload in step 6, next to their source files. Gitignored.
    - `release-manifest.json` at repo root — local asset map.
      Gitignored.
    - One row per module appended to `data/build/registry/releases.json`
      — local ledger read by `list_releases()`.
      Gitignored.

    Drop `RESOLVEKIT_RELEASE_EXECUTE=1` for a dry run that prints the
    planned actions without writing anything. It needs the same packs.

3. **Sync the aggregate manifest.**

    ```bash
    uv run python -m scripts.release.sync_manifest
    ```

    Regenerates `src/resolvekit/_data/manifest.json` from the module
    catalogue, the bundled databases, and the release details in the
    `metadata.json` of the remote packs. This file IS tracked and ships in the wheel — the
    runtime reads it to know what modules exist and where to download
    remote ones from.

    The runtime recognizes resolvekit's own packs by the digests in this file.
    Until you run this step, a rebuilt pack follows the matching rules for user
    data, so run evaluations after it.

    !!! info "Why two manifests"
        `release-manifest.json` (repo root, gitignored) is the local
        asset-staging map for the release script's bookkeeping.
        `src/resolvekit/_data/manifest.json` (tracked, in the wheel) is
        what the runtime loads. They are different shapes; don't confuse
        them.

4. **Verify.**

    ```bash
    uv run python -m scripts.release.verify_bundled_data
    ```

    Expected output:

    ```
    OK: verified 16 module(s) from .../manifest.json
    ```

    Bundled modules are checked for sqlite presence + SHA-256 match.
    Remote modules are checked for `metadata.json` presence plus a
    populated `remote_artifacts['sqlite']` — their real bytes live on the
    release, not locally.

5. **Commit and push the data-release PR.**

    Stage the metadata + manifest changes, then commit and push the release
    branch for review. Do not push directly to `main`.

    ```bash
    git add src/resolvekit/_data/
    git commit -m "data: refresh to data-v2026.12"
    git push origin HEAD
    ```

6. **Stage and upload the GitHub release.**

    Stage exactly the assets recorded in `release-manifest.json`. The script
    generated their prefixed names and locations in step 2.

    ```bash
    STAGE=/tmp/rk-release-data-v2026.12
    export STAGE
    mkdir -p "$STAGE"
    uv run python - <<'PY'
    import json
    import os
    import shutil
    from pathlib import Path

    manifest = json.loads(Path("release-manifest.json").read_text())
    assets = manifest["assets"]
    assert len(assets) == 12, f"expected 12 remote assets, got {len(assets)}"
    stage = Path(os.environ["STAGE"])
    for asset in assets:
        source = Path(asset["local_path"])
        destination = stage / asset["asset_name"]
        if source.name != destination.name:
            raise RuntimeError(f"unexpected asset name: {source.name}")
        shutil.copy2(source, destination)
    PY
    ```

    Twelve assets total (6 remote tiers × 2 artifacts). The asset names
    must match `metadata.remote_artifacts[*].url`'s last path segment —
    the runtime fetches by exact filename. The `release_data` stdout
    summary at the end of step 2 lists them.

    Create the release against the exact reviewed PR head, before merging the
    PR. This keeps the release assets and their committed metadata on the same
    commit.

    ```bash
    RELEASE_HEAD=$(git rev-parse HEAD)
    gh release create data-v2026.12 "$STAGE"/*.gz \
        --repo jm-rivera/resolvekit \
        --target "$RELEASE_HEAD" \
        --title "Data v2026.12" \
        --notes "Geo remote-tier datapack assets (admin1-5, cities)."
    ```

    !!! warning "Heads up: upload before merging the PR"
        The committed `metadata.json` files point at the release URLs.
        If the package release ships before the assets are uploaded, anyone who does
        `pip install` and uses a remote module gets a 404 until you catch
        up. Always: upload, then merge and tag.

7. **Clean the source tree.**

    Remove the now-published bytes for remote tiers (gitignored but disk
    is finite — admin4 alone is ~365 MB uncompressed):

    ```bash
    for tier in admin1 admin2 admin3 admin4 admin5 cities; do
        d="src/resolvekit/_data/geo/$tier"
        rm -f "$d/entities.sqlite" "$d/symspell.dict" "$d"/geo-*.gz
    done
    ```

    Leave bundled-tier sqlites and symspell files in place — those ship
    in the wheel.

8. **Verify, merge, and tag the package release.**

    Confirm a remote download works before merging the reviewed data-release
    PR. Merge the PR after that verification. Then update the local checkout
    to the merged `main` commit, verify that it contains the reviewed head and
    package version, and create the Python package tag.

    ```bash
    git fetch origin main
    git checkout main
    git merge --ff-only origin/main
    git merge-base --is-ancestor "$RELEASE_HEAD" HEAD
    uv run python -c "import pathlib, tomllib; assert tomllib.loads(pathlib.Path('pyproject.toml').read_text())['project']['version'] == '0.1.14'"
    git tag v0.1.14
    git push origin v0.1.14
    ```

## Verify it worked

```bash
uv run python -c "
import resolvekit
r = resolvekit.default()
print('data_version:', r.info.data_version)
print(r.resolve('Italy').entity_id)
"
```

Expected: `data_version: 2026.12`, `country/ITA`. Then trigger a remote
module download to confirm the GitHub release assets resolve and the
per-artifact checksums match the stamped `metadata.json`:

```bash
uv run python -c "
import resolvekit
resolvekit.configure(auto_download=True)
resolvekit.download('geo.admin5', force=True)
"
```

Expected: progress bars for `geo-admin5-entities.sqlite.gz` and
`geo-admin5-symspell.dict.gz`, then a clean exit. `admin5` is the
cheapest tier to test against (~1.9 MB sqlite, ~38 KB dict). Cache
state can be inspected via `resolvekit.modules()`; cache files land at
`$XDG_CACHE_HOME/resolvekit/`, defaulting to `~/.cache/resolvekit/`.
Run this download check before merging the data-release PR. `force=True`
fetches the newly uploaded assets even when a local cache already contains
the previous release's bytes.

## Replacing a published release

Last resort. GitHub release tags are meant to be immutable — anyone
who's installed the wheel and used a remote module has cached bytes
whose SHA matches the released ones. Deleting a release and re-uploading
different bytes at the same tag breaks those consumers (they hit a
checksum mismatch at load time, not a silent wrong-data failure, but
they're stuck until they `resolvekit.clear_cache()`).

The default answer is **bump the CalVer**, not delete.

### Bump the CalVer (the safe path)

1. Fix the source data, builder code, or whatever caused the bad
   release.
2. Re-run steps 1–8 with a fresh CalVer (e.g. `2026.12` →
   `2026.12.1`, or just the next month).
3. Edit the bad release's notes on GitHub to flag the supersession so
   anyone landing on it via search knows:

    ```bash
    gh release edit data-v2026.12 \
        --notes "Superseded by data-v2026.12.1 — do not use."
    ```

The bad release stays tagged but visibly deprecated. Existing consumers
keep working off their cached bytes; new consumers see the warning.

### Delete and re-cut at the same CalVer (narrow window only)

Only safe within the same publish session, before any downstream
consumer has pulled the assets — practically, between `gh release
create` and the `git push` that ships the matching metadata. After
that, assume consumption.

1. **Delete the release and tag.**

    ```bash
    gh release delete data-v2026.12 --cleanup-tag --yes
    ```

    The `.gz` assets are gone from GitHub and cannot be restored from
    there. Keep the local staging copy in `/tmp/rk-release-data-vYYYY.MM/`
    until you're sure you're done.

2. **Roll back the local release ledger** so the conflict guard
   doesn't see a stale row for the same CalVer. There's no API; edit
   the JSON:

    ```bash
    # Drop every "version": "2026.12" object from the releases array
    $EDITOR data/build/registry/releases.json
    ```

3. **Re-cut from step 2 of the main flow.** The new run's
   `gz_sha256` values will differ from the previous attempt's (gzip
   embeds a timestamp), so the per-module `metadata.json` files get
   re-stamped with the new hashes. Commit those before pushing.

!!! warning "Heads up: don't force-push deleted-release metadata over an already-pushed commit"
    If the bad-release commit has been pushed, anyone who pulled
    main has the old metadata pointing at hashes for assets that no
    longer exist. A force-push to "fix" it requires every consumer
    to re-pull. Prefer the bump path once code has been pushed.

## Troubleshooting

**`Refusing to re-release data-vX.YY: a GitHub release tag with that
name already exists.`** — Tag is immutable. Bump the CalVer and re-run
from step 2.

**Calibrator missing after a targeted rebuild.** The builder doesn't
produce calibrators and `_publish_pack` swaps the module directory
atomically. Restore from the previous release commit:

```bash
git checkout <prev-release-commit> -- \
    src/resolvekit/_data/geo/countries/geo_calibrator.json
```

Then re-add it to the module's `metadata.json` under `artifacts` and
`checksums`:

```json
"artifacts": {
    "symspell": "symspell.dict",
    "calibrator": "geo_calibrator.json"
},
"checksums": {
    "sqlite": "...",
    "symspell": "...",
    "calibrator": "<sha256 of the restored file>"
}
```

Re-run step 3 (`sync_manifest`) and step 4 (`verify_bundled_data`).

**Gzip hashes differ between runs.** Release compression uses a zero
timestamp and level 6. Check the source bytes, asset name and compression
library version. Upload the files from the same run as the staged metadata
so the compressed and unpacked checksums both match.

**Pre-commit hook auto-fix conflicts with unstaged WIP.** Pre-commit
stashes unstaged changes before running hooks; if a hook then modifies
a staged file in a way that conflicts with the stash, the commit is
rolled back. Workaround: `git stash push --keep-index` first, commit,
then `git stash pop`.

## See also

- `scripts/release/release_data.py` — the script that does the heavy
  lifting in step 2. Read `_prepare_remote_module` for the per-artifact
  gzip + spec generation.
- `scripts/release/sync_manifest.py` — manifest regeneration.
- `src/resolvekit/_core/datapack.py` — `RemoteArtifactSpec` and the
  `DataPackMetadata` validator that enforces the artifacts /
  remote_artifacts key parity.
- `src/resolvekit/_core/remote.py` — runtime download flow. The atomic
  guarantee (clear cache on partial failure) lives in
  `download_module_data`.
