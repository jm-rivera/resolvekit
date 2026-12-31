# How to work offline and manage data packs

resolvekit ships with two classes of modules:

**Bundled** — packaged inside the wheel, available immediately with no network access. Ten modules across geo and org:

| Module | Domain |
|---|---|
| `geo.countries` | Countries |
| `geo.regions` | World regions (sub-continental groupings) |
| `geo.continents` | Continents |
| `geo.continental_unions` | Continental unions (AU, EU, ASEAN, …) |
| `org.channels` | OECD CRS channels of delivery. Loads only when you name it in `from_modules()` |
| `org.companies` | 498 large companies |
| `org.data_sources` | Data sources |
| `org.governments` | National governments |
| `org.institutions` | Development finance institutions, such as donors and lenders, and UN bodies |
| `org.political_parties` | Political parties of the United States and Puerto Rico |

**Remote** — not bundled. Fetched on demand from GitHub Release `data-v2026.12` and verified by checksum. All six are in the `geo` domain:

| Module | Installed size |
|---|---|
| `geo.admin1` | 12 MB |
| `geo.admin2` | 100 MB |
| `geo.admin3` | 162 MB |
| `geo.admin4` | 382 MB |
| `geo.admin5` | 10 MB |
| `geo.cities` | 156 MB |

!!! warning "Heads up"
    `geo.admin2` through `geo.admin4` together exceed 600 MB. Download only the levels you actually query. If you only need country-level geo, use [`Resolver.lite()`](#resolverlite-for-small-footprint) and skip all six remote packs entirely.

## Development finance catalogue

The wheel also includes an opt-in catalogue. Open it with
`resolvekit.catalogues.development_finance()`. It builds a separate local index
on first use. Pass `cache=False` to avoid reusing a cached index.
Use `entity("915", from_system="dac")` for a DAC code or
`entity("AsianDevelopmentBank", from_system="dcid")` for a DFO identifier. Both return the same organization. UN organization
identifiers use the separate `undata:org` code system.

## Check what's installed

`rk.modules()` reads the on-disk manifest and cache state. It never makes a network request.

```python
import resolvekit as rk

for m in rk.modules():
    status = "ready" if m.is_available else "not downloaded"
    print(f"{m.module_id}: {m.distribution}, {status}")
```

Output on a fresh install (no remote packs downloaded yet):

```
geo.admin1: remote, not downloaded
geo.admin2: remote, not downloaded
geo.admin3: remote, not downloaded
geo.admin4: remote, not downloaded
geo.admin5: remote, not downloaded
geo.cities: remote, not downloaded
geo.continental_unions: bundled, ready
geo.continents: bundled, ready
geo.countries: bundled, ready
geo.regions: bundled, ready
org.channels: bundled, ready
org.companies: bundled, ready
org.data_sources: bundled, ready
org.governments: bundled, ready
org.institutions: bundled, ready
org.political_parties: bundled, ready
```

Each `ModuleInfo` object also carries `download_size_mb` for remote modules, so you can tally the download cost before committing:

```python
total_mb = sum(
    m.download_size_mb
    for m in rk.modules()
    if m.distribution == "remote" and not m.is_available and m.download_size_mb
)
print(f"Remote packs not yet downloaded: {total_mb:.0f} MB")
```

## Download packs on demand

`rk.download()` accepts either a single module ID or a domain name:

```python
# Download one module
rk.download("geo.cities")

# Download all remote modules in a domain
rk.download("geo")

# Re-download even if already cached
rk.download("geo.cities", force=True)
```

`rk.download_all()` downloads every remote module in the installed package:

```python
rk.download_all()

# Force re-download of everything
rk.download_all(force=True)
```

Both functions return a `dict[str, Path]` mapping module ID to the on-disk cache path. They skip any module that's already cached (unless `force=True`).

The default resolver does not load downloaded packs. Name the modules that you need:

```python
from resolvekit import Resolver

rk.download("geo.cities")
resolver = Resolver.from_modules(module_ids=["geo.countries", "geo.cities"])
resolver.resolve_id("São Paulo")
```

To use them in module-level functions, and in the dataframe accessors without `resolver=`, [override the default resolver](override-the-default-resolver.md):

```python
with rk.override(resolver):
    rk.resolve_id("São Paulo")
```

If the cache holds only the data of another release, as after an upgrade, naming the module raises `DataPackNotAvailableError`. Its message says so and names the `download()` call, and its `other_release_module_ids` lists the modules.

## Configure cache directory

By default, packs land in `~/.cache/resolvekit` (XDG-compliant on Linux, equivalent on macOS/Windows).

To redirect to a project-local directory:

```python
import resolvekit as rk

rk.configure(cache_dir="./packs", auto_download=False)
```

`rk.configure()` discards the default resolver, so the next call to any module-level function opens a new one with the new settings. The old one is not closed. A resolver, view or group that you obtained from it keeps working, and its connections are released when nothing uses it. A result needs its resolver to be alive for `explain()`, and for shortcuts such as `iso3` when its `entity` is not populated, so keep a reference to `rk.default()` if you need them later. `rk.reset()` closes it.

You can also set the directory with an environment variable — useful in CI or containers where you don't want to modify code:

```
RESOLVEKIT_CACHE_DIR=/data/resolvekit/packs
```

The cache directory also holds compiled spelling dictionaries. resolvekit signs them with a key in `~/.resolvekit` and rebuilds any that fail the check. If the home directory is read-only or belongs to another user, as in many containers, move the key to a directory that only the current user can access:

```bash
RESOLVEKIT_KEY_DIR=/var/lib/my-service/resolvekit-key
```

Without a key, each process rebuilds the dictionaries and logs one warning.

### Auto-download

With `auto_download=True`, a resolver that names a remote pack downloads it on opening if it is missing, rather than raising `DataPackNotAvailableError`. The default resolver names no remote pack:

```python
rk.configure(cache_dir="./packs", auto_download=True)
```

This is convenient in development. For production pipelines, pre-download explicitly so resolver construction doesn't block on network.

The equivalent environment variable:

```
RESOLVEKIT_AUTO_DOWNLOAD=1
```

`RESOLVEKIT_AUTO_DOWNLOAD` and `RESOLVEKIT_OFFLINE` accept `1`, `true`, `yes` and `on`, or `0`, `false`, `no` and `off`, in any letter case. An empty value counts as unset. Any other value raises `EnvironmentVariableError`, a `ValueError`, when the variable is read. A value passed to `rk.configure(auto_download=...)` takes precedence over `RESOLVEKIT_AUTO_DOWNLOAD`.

A download that fails or arrives corrupt raises [`DownloadError`](../reference/api.md#downloaderror), which names the module and, if one file is at fault, its URL.

## Clear the cache

`rk.clear_cache()` deletes downloaded data from disk.

```python
# Remove one pack
rk.clear_cache("geo.cities")

# Remove all downloaded packs
rk.clear_cache()
```

A new data version is stored beside the old one, because another process may still be reading the old files. Old versions stay on disk until you call `rk.clear_cache()`. If a download is killed, the next `rk.download()` of that module removes its partial files once they are a day old.

Before clearing, close the resolvers that use the deleted packs.

## The offline-reproducible pattern

Pre-download once while you have network access, then run with no network. The download is pinned to release tag `data-v2026.12` and the checksum is verified on every fetch — re-downloading the same tag with `force=True` produces byte-identical files.

```python
# --- setup.py (run once, with network) ---
import resolvekit as rk

rk.configure(cache_dir="./packs")
rk.download("geo.countries")   # already bundled, skipped
rk.download("geo.cities")      # fetched and verified

# --- pipeline.py (runs offline) ---
import resolvekit as rk
from resolvekit import Resolver

rk.configure(cache_dir="./packs")
# The resolver reads the cached packs and makes no network calls.
resolver = Resolver.from_modules(module_ids=["geo.countries", "geo.cities"])
result = resolver.resolve_id("Nairobi")
```

To enforce that no network calls happen at all, set `RESOLVEKIT_OFFLINE=1`. resolvekit raises `DataPackNotAvailableError` if anything attempts a download:

```
RESOLVEKIT_OFFLINE=1 python pipeline.py
```

## `Resolver.lite()` for small footprint

`Resolver.lite()` loads only the four bundled country-level modules (`geo.countries`, `geo.regions`, `geo.continents`, `geo.continental_unions`). It skips the six remote packs entirely — no download needed, lower memory use, faster cold start.

```python
from resolvekit import Resolver

r = Resolver.lite()
print(r.domains)          # ['geo']
r.resolve_id("Germany")   # 'country/DEU'
r.resolve_id("Japan")     # 'country/JPN'
```

Choose `Resolver.lite()` when:

- You only need country, region, or continental-union lookups.
- You're running in a memory-constrained environment.
- You want to avoid downloading any remote packs at all.

Choose `Resolver.auto()` (the default) when you need org module coverage. For admin and city packs, name the modules in `Resolver.from_modules()`.

`Resolver.lite()` accepts the same options as `Resolver.auto()`, including `cache_size` and `capabilities`. To add one admin level on top of the lite base:

```python
r = Resolver.lite(module_ids=["geo.countries", "geo.admin1"])
```

??? abstract "Under the hood"
    `Resolver.lite()` calls `Resolver.from_modules()` with the module IDs
    `["geo.countries", "geo.regions", "geo.continents", "geo.continental_unions"]`.
    The SymSpell fuzzy-match index for each pack is built lazily on the first
    fuzzy query, so exact-name and code lookups have no extra startup cost.

## Next

- [Explanation: offline data and pack management](../explanation/offline-and-data-packs.md) — why the two-tier bundled/remote split exists, how checksums work, and how to mirror releases for air-gapped environments.
- [Getting started: installation](../getting-started/install.md) — install resolvekit, choose extras, and run your first resolution.
