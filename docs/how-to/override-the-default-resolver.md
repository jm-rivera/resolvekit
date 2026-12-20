# Override the default resolver

Use `rk.override(resolver)` when code you call uses ResolveKit's module-level API and you want it to use a specific `Resolver` for the duration of a test or operation. The context manager yields the resolver you pass in.

```python
import resolvekit as rk

with rk.Resolver.from_modules(
    module_ids=["geo.countries"], default_to="iso3", warm=False,
) as countries:
    with rk.override(countries) as active:
        assert rk.default() is active
        assert rk.resolve("France") == "FRA"
```

The innermost override supplies the resolver for module-level lookups, diagnostics, and the pandas and Polars accessors. Leaving a `with` block restores the previous binding, including when an exception propagates. `rk.configure()` and `rk.reset()` still operate on the process default. Prefer a separately constructed resolver when overriding so those functions cannot close the same instance while it is in use.

Keep the resolver open while anything uses it. `rk.to()` binds the resolver immediately, and a lazy Polars expression binds it when you build the expression. Both can run after the override ends if the resolver is still open.

Use a normal `with` block inside `async def`. Concurrent tasks have separate contexts, and a task created inside the block inherits the active binding. A copied context can keep using that binding after the original block exits. Threads follow Python's context propagation rules. For example, `asyncio.to_thread()` copies the current context.

In a forked child, looking up the default while a parent override is active raises `RuntimeError`. Construct a resolver in the child and use a new `rk.override()` around its lookups. When all inherited override scopes have exited, the child's normal process default is available.
