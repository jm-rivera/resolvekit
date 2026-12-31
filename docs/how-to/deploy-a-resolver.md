# Deploy a verified resolver

Use `resolver.snapshot()` to retain the selected catalogue and effective matching plan. A snapshot can open independent resolvers after the original resolver has closed. `snapshot.id` is the verified fingerprint and `snapshot.size_bytes` reports the retained data size.

```python
from resolvekit import Resolver

resolver = Resolver.from_modules(module_ids=["geo.countries"])
snapshot = resolver.snapshot()
resolver.close()

replay = snapshot.open()
print(replay.fingerprint() == snapshot.id)  # True
print(replay.resolve("France", to="iso3"))  # FRA
replay.close()
snapshot.close()
```

Closing a snapshot prevents new opens. Resolvers already opened from it can continue using their retained data until they close.

## Export and reopen offline

Export to a new directory whose parent already exists. Keep the ID in your release metadata alongside the exported directory.

```python
from pathlib import Path

from resolvekit import Resolver

resolver = Resolver.from_modules(module_ids=["geo.countries"])
snapshot = resolver.snapshot()
resolver.close()

bundle_path = snapshot.export(Path("geo-release"))
release_id = snapshot.id
snapshot.close()

deployed = Resolver.from_bundle(bundle_path, strict=True)
if deployed.fingerprint() != release_id:
    deployed.close()
    raise ValueError("Unexpected resolver release")
print(deployed.resolve("France", to="iso3"))  # FRA
deployed.close()
```

The bundle can move to another path without changing its fingerprint. Its files and folders have the modes that your umask gives, so with the usual umask of 022 a service that runs as another user can open it.

Some matching rules apply only to resolvekit's own modules. For example, "DEM" does not match the Democratic Party in the bundled data, but a code "DEM" in your own data matches. Snapshots and bundles record which modules are resolvekit's own, so the same rules apply in a later version that comes with newer data.

## Open a bundle on a different runtime

`Resolver.from_bundle()` always checks the data files and settings against the digests recorded at export, and raises `BundleError` if they differ. A bundle in a later format, or with data packs that need a later resolvekit, also raises `BundleError`, and the message names the version.

The bundle also records the runtime that exported it: the Python minor version, the SQLite, Unicode, resolvekit and dependency versions, and the resolvekit code that the bundle uses. If any of these differ, the resolver opens and a `ResolvekitWarning` lists them:

```text
ResolvekitWarning: The bundle was exported from a different runtime: python (bundle CPython 3.12, runtime CPython 3.13); sqlite (bundle 3.45.1, runtime 3.53.1); resolvekit code: geo. Its answers may differ.
```

Pass `strict=True` to raise `BundleError` instead:

```python
deployed = Resolver.from_bundle(bundle_path, strict=True)
```

The recorded code is the shared matching code and the packs for the domains in the bundle. A change to organization code does not affect a bundle that holds only countries. A domain of your own is recorded as the `custom` pack. Organization and custom bundles also record the geo pack, because `parse()` uses its rules for them.

A fingerprint covers the same runtime and code, so it equals the exported ID only on a matching runtime. Use `strict=True` when you compare fingerprints, and export and open the bundle in the same container image.

## Know what a resolver reads and writes

`Resolver.from_bundle()` reads the bundle where it is and writes nothing. It checks every file, then copies the databases and the spelling dictionaries to memory, which takes about as much memory as the bundle has on disk. A later change to the bundle, or its removal, does not reach the answers. `fingerprint()`, `snapshot()`, `augment()` and `variant()` read its files again and raise an error if they changed, so keep the bundle in place if you call these.

A bundle larger than 64 MB, such as one with `geo.cities`, is copied to the temporary directory instead, and needs about three times its size there. A resolver removes its copy when it closes. A worker that is terminated leaves it, and `multiprocessing.Pool` terminates its workers at the end of a `with` block. Call `close()` and `join()` on the pool instead.

## Fork after opening

Servers that preload the application can open one resolver before they fork. Each worker queries the inherited resolver through its own database connections. Closing it in a worker leaves the parent's resolver and files in place.

Fork while no other thread uses a resolver or `sqlite3`. SQLite has locks of its own, and a worker that inherits one in the locked state waits forever. Open the resolver with `warm=False` and call `resolver.warm()` before the fork, so that no warm-up thread is running. A bundle keeps the `warm` setting of the resolver it was exported from, so export it from one opened with `warm=False`.

## Use a resolver in worker processes that do not fork

A resolver holds database connections, so it cannot be pickled or sent to a worker of a `spawn` pool. Open it in each worker, or export a bundle once and give the workers its path:

```python
def start_worker(bundle_path):
    global resolver
    resolver = Resolver.from_bundle(bundle_path)


pool = multiprocessing.get_context("spawn").Pool(4, start_worker, (bundle_path,))
```

The functions of the package, such as `rk.resolve()`, open their own resolver in each worker.

## Choose between threads and processes

Several threads can share a resolver, but they do not answer more queries a second than one thread does. The work is Python code, and Python runs one thread of it at a time. Use worker processes to answer more: with four processors, four processes give three to four times as many suggestions a second as one.

Threads can make `suggest()` slower, because each search passes control between them. With the bundled data, four threads give about as many suggestions a second as one for a mix of texts, and down to half as many for a text that few names match. With `geo.cities` loaded, they give a little more than half as many for texts of one or two letters, because SQLite makes large searches wait for one another. `SQLiteTuning(pool_size=1)` avoids that second loss. A higher `pool_size` does not help.

## Run in a read-only container

The bundled data and bundles up to 64 MB open without a writable directory. The default resolver combines its modules into one database, keeps it in the cache directory if it can, and otherwise builds it in memory at each start, which takes about 0.2 seconds longer. To avoid that, open the resolver once when you build the image, with `RESOLVEKIT_CACHE_DIR` set to a directory of the image, and set the same variable in the container.

A combination of modules larger than 64 MB needs the cache directory or the temporary directory. If neither has room, the error says how much is needed. Databases in memory need SQLite 3.36 or later, which `sqlite3.sqlite_version` shows. With an older version, the temporary directory is used.

## Keep the compiled cache in a container

Set `RESOLVEKIT_KEY_DIR` if the service cannot write a private file to its home directory. See [Configure cache directory](work-offline-and-manage-data-packs.md#configure-cache-directory).

## Choose a recipe or a snapshot

| Goal | API |
| --- | --- |
| Inspect matching and availability | `resolver.profile` |
| Verify the effective data and plan | `resolver.fingerprint()` |
| Rebuild from source settings or new tables | [`ResolverSpec`](rebuild-a-resolver.md) |
| Keep the verified selection for later opens | `resolver.snapshot()` and `snapshot.open()` |
| Transfer that selection to another machine | `snapshot.export(path)` and `Resolver.from_bundle(path)` |

Fingerprinting and snapshot capture can read the catalogue files. A resolver whose data changed after opening or whose effective implementation cannot be verified raises `FingerprintError`.

A function or class of your own cannot be inspected, so these resolvers have no fingerprint and no snapshot:

| Resolver with | Use instead |
| --- | --- |
| A capability without a `version` | `version = "..."` in its class |
| A domain pack of your own | `Resolver.from_records()` for the data, and a [capability](write-your-own-capability.md) with a version for the rules |
| A normalizer class of your own | Text changed before the call |
| A `SentinelBlocklist` subclass | `SentinelBlocklist(extra=...)` or `SentinelBlocklist(replace=...)` |
| A trace sink passed as `trace=` | `trace=True` |
| A `Resolver` subclass that replaces a method | A class that holds a resolver |

A fingerprint identifies an effective resolver. Query context, dates, and benchmark conditions belong with the evaluation results for each run.


## Local dictionary cache

Large spelling dictionaries can be slow to build. ResolveKit authenticates locally compiled entries before reusing them in another process. It keeps a per-user key at `~/.resolvekit/compiled-cache-key-v1`, separate from the configured cache directory. If the key is unavailable or verification fails, the resolver rebuilds the dictionary from its source data. Keep the key private. Snapshot exports contain neither the key nor the compiled cache.
