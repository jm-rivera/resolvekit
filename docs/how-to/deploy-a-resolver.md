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

deployed = Resolver.from_bundle(bundle_path)
if deployed.fingerprint() != release_id:
    deployed.close()
    raise ValueError("Unexpected resolver release")
print(deployed.resolve("France", to="iso3"))  # FRA
deployed.close()
```

The bundle can move to another path without changing its fingerprint. `Resolver.from_bundle()` verifies the bundle against its recorded data and implementation before returning a resolver. In deployment, compare that resolver's fingerprint against the expected ID from trusted release metadata. Supply trusted extension bindings with `extensions=` if the bundle declares application sources.

Export and open the bundle with the same SQLite, resolvekit, and dependency versions, for example in the same container image. Python must match to the minor version, so a bundle from 3.12.4 opens on 3.12.9 but not on 3.13. `Resolver.from_bundle()` raises `BundleError` for a mismatched runtime and names each version that differs.

## Fork after opening

Servers that preload the application can open one resolver before they fork. Each worker queries the inherited resolver through its own database connections. Closing it in a worker leaves the parent's resolver and files in place.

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

Fingerprinting and snapshot capture can read the catalogue files. A resolver whose data changed after opening or whose effective implementation cannot be verified raises `FingerprintError`. A fingerprint identifies an effective resolver. Query context, dates, and benchmark conditions belong with the evaluation results for each run.


## Local dictionary cache

Large spelling dictionaries can be slow to build. ResolveKit authenticates locally compiled entries before reusing them in another process. It keeps a per-user key at `~/.resolvekit/compiled-cache-key-v1`, separate from the configured cache directory. If the key is unavailable or verification fails, the resolver rebuilds the dictionary from its source data. Keep the key private. Snapshot exports contain neither the key nor the compiled cache.
