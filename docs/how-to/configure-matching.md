# Configure matching

Pass `capabilities` when you open a resolver to select the matching behaviour for its domains. Omit the argument to use the pack defaults.

Capabilities choose what is looked up. [`min_tier`](../reference/api.md#resolve) on a call chooses which kinds of match are accepted.

```python
from resolvekit import Resolver
from resolvekit.capabilities import ExactMatching

resolver = Resolver.from_modules(
    module_ids=["geo.countries"],
    capabilities=[ExactMatching()],
)

print(resolver.resolve("Deutschland", to="iso3"))  # DEU
print(resolver.resolve_id("DEU", from_system="iso3"))  # country/DEU
print(resolver.resolve_id("Frnace"))  # None
resolver.close()
```

The same keyword works when you bring your own records. A context manager is optional. When you manage the lifetime yourself, close the resolver after the last lookup.

`close()` immediately rejects new queries. Running queries and background warm-up can finish after it returns. The last active operation releases the stores. Calls waiting for an exhausted connection pool are cancelled. A borrowed store iterator keeps its files until you exhaust or close it. Deferred cleanup errors are logged so the running query keeps its result.

```python
import resolvekit as rk
from resolvekit.capabilities import ExactMatching, FullTextSearch

companies = [{"key": "A17", "name": "Aster Marine"}]
resolver = rk.Resolver.from_records(
    companies, name="name", id="key",
    capabilities=[ExactMatching(), FullTextSearch()],
)
try:
    print(resolver.resolve_id("Aster Marine"))  # custom/A17
finally:
    resolver.close()
```

| Capability                              | Behaviour                                                                                                                                                   |
| --- | --- |
| `ExactMatching()` | Look up stored codes, names, and aliases after normalizing the input, also when the input writes a name in [another form](../explanation/how-resolution-works.md#candidate-generation), such as `"Korea (Republic of)"`. |
| `FullTextSearch()` | Retrieve candidates through the pack's full-text index. Explicit selection requires that index. |
| `FuzzyMatching()` | Enable the pack's approximate candidate retrieval and fuzzy reranking. This includes names typed without their accents and, for places, countries behind a phrase such as "republic of". Retrieval depends on the loaded data and indexes, and reranking requires candidates. |
| `DefaultMatching()` | Use each domain pack's standard matching selection. |
| `PreferTypes(types)` | Break ties between exact matches in favour of one or more entity types. |
| A class of your own | Ask your own code as well. See [Write your own capability](write-your-own-capability.md). |

Exact matching applies the pack's normalization, context constraints, and decision policy. A stored alias can resolve, and multiple eligible entities for a code or name can still produce ambiguity. The candidate matching selection also governs linking after span detection in `parse()`. Explicit code lookup with `from_system=` uses the stored code index. `suggest()` uses its own prefix, token, and optional fuzzy retrieval over stored names, and asks your own [rerankers](rerank-candidates.md).

## Choose between `ExactMatching()` and `min_tier="exact"`

Both accept only codes and names, including aliases. They differ when a weaker candidate competes with an exact one.

- `ExactMatching()` looks up codes and names only. No weaker candidate is found, so none can compete with an exact match.
- `min_tier="exact"` runs all of the built-in matching that the resolver has, decides, and then removes the weaker candidates. If a weaker candidate made the result ambiguous, it stays ambiguous, even when one exact candidate is left.

"Agency for International Development" is the name of a United States agency. Full-text search also finds agencies of Indonesia, Mexico and Spain whose longer names hold these words, with scores close enough to compete:

```python
from resolvekit import Resolver
from resolvekit.capabilities import ExactMatching

default = Resolver.auto()
exact = default.variant(capabilities=[ExactMatching()])

result = default.resolve("Agency for International Development", min_tier="exact")
print(result.status)  # ambiguous
print([c.entity_id for c in result.candidates])  # ['org/oecd:agency:USA:1']

print(exact.resolve_id("Agency for International Development"))  # org/oecd:agency:USA:1
exact.close()
default.close()
```

Use `min_tier="exact"` when a wrong match costs more than a gap. `ExactMatching()` gives the only entity that stores a name, also when longer names hold it. A name that [needs its country](refine-resolution-with-context.md#limit-aid-agencies-to-one-donor) stays ambiguous.

## See the threshold in effect

Each pack accepts a match from a score of its own. The profile shows it:

```python
from resolvekit import Resolver

resolver = Resolver.from_modules(module_ids=["geo.countries"])
profile = resolver.profile.for_domain("geo")
print(profile.threshold, profile.score_basis)
resolver.close()
```

`score_basis` says how the scores are made, and `early_accept` names the rule that accepts a match before the threshold applies.

## Prefer an entity type

`PreferTypes` sets the type preference for the whole resolver. It has the same meaning as `prefer_types=` on a call. A selection that holds only `PreferTypes` uses `DefaultMatching()`, and `resolver.profile` reports the methods as implied. The same holds for a selection with only capabilities of your own.

```python
from resolvekit import Resolver
from resolvekit.capabilities import PreferTypes

resolver = Resolver.auto(
    capabilities=[PreferTypes("org.institution")],
)

print(resolver.resolve_id("OSCE"))  # org/oecd:provider:978
print(resolver.resolve("OSCE", prefer_types=None).status)  # ambiguous
resolver.close()
```

A tie resolves when exactly one of the exact matches has a preferred type or a subtype. Pass a list to prefer several types. Their order has no effect. All other results stay the same. A type that no loaded module has raises a `ResolvekitWarning` when the resolver opens.

`prefer_types=` on a call replaces the resolver's preference, and `prefer_types=None` turns it off for that call. The preference applies to `resolve()`, `resolve_id()`, `require_id()`, `bulk()`, `parse()`, `parse_bulk()`, output views, the module functions and the pandas and polars accessors. `parse()` and `parse_bulk()` have no `prefer_types` argument. `snap()` uses the resolver's preference to choose between candidates that share the name or code in the query, and takes no `prefer_types` argument. The preference does not apply to `entity()`, `suggest()` or the names passed to the group methods.

## Select behavior for each domain

Declarations outside `ForDomain` apply to every selected domain. A declaration in `ForDomain` applies only to the domain it names, and overrides the outside declaration of the same kind. This example matches exactly in every domain except organizations:

```python
from resolvekit import Resolver
from resolvekit.capabilities import (
    DefaultMatching,
    ExactMatching,
    ForDomain,
)

resolver = Resolver.auto(
    domains=["geo", "org"],
    capabilities=[
        ExactMatching(),
        ForDomain("org", [DefaultMatching()]),
    ],
)

print(resolver.profile.for_domain("geo").fuzzy_retrieval.enabled)  # False
print(resolver.profile.for_domain("org").fuzzy_retrieval.enabled)  # True
resolver.close()
```

Use the names in `resolver.domains` in `ForDomain`, such as `geo`, `org`, `custom`, or the `domain` you gave to `from_records()`. The place of `ForDomain` in the list does not affect what it overrides.

`ForDomain` goes by the modules that hold the records, and `domain=` by what the records are. The UN, the EU, NATO and other bodies with member countries are records of `geo` modules, and `domain="org"` finds them too. So `ForDomain("geo", ...)` configures their matching, also in a call with `domain="org"`, and `ForDomain("org", ...)` leaves them as they are. See [Limit it to one domain](write-your-own-capability.md#limit-it-to-one-domain) for a capability of your own.

| Kind | Effect in `ForDomain` | Declared twice in one scope |
| --- | --- | --- |
| `ExactMatching`, `FullTextSearch`, `FuzzyMatching`, `DefaultMatching` | Together they form one matching selection, which replaces the whole outside selection. | The same method twice raises `ValueError`. `DefaultMatching` includes the other three. |
| `PreferTypes` | Replaces the outside preference. | The later one wins. |
| A class of your own | Is added to those outside. | An equal instance twice raises `ValueError`, also when one is outside `ForDomain`. |

To add a method for one domain, repeat the others in its scope. `[ExactMatching(), ForDomain("org", [FuzzyMatching()])]` uses only fuzzy matching for organizations, and `[ExactMatching(), ForDomain("org", [ExactMatching(), FuzzyMatching()])]` uses both. A scope without a matching method keeps the outside selection. If a selection names any matching method, every active domain needs at least one matching method that can find candidates, or the resolver does not open. List `DefaultMatching()` for every domain, or `ForDomain("org", [DefaultMatching()])` for one.

A scoped preference applies only to candidates from its domain. When entities from several domains tie, each candidate is checked against the preference of its own domain, and the tie resolves if exactly one is preferred.

## Inspect and compare selections

`resolver.capabilities` contains the frozen declarations. `resolver.profile` describes the effective configuration without loading additional indexes. Each feature reports whether the pack supports it, whether the selected data make it available, whether it is enabled, and why. Use `profile.for_domain(domain)` for domain-specific matching, thresholds, and code systems.

A variant opens an independent resolver over the same selected catalogue and overlays. Pass its full replacement selection as a list. `[DefaultMatching()]` gives the default matching. Closing the original leaves the variant's stores and caches available.

```python
from resolvekit import Resolver
from resolvekit.capabilities import ExactMatching

baseline = Resolver.from_modules(module_ids=["geo.countries"])
candidate = baseline.variant(capabilities=[ExactMatching()])
baseline.close()

print(candidate.resolve("France", to="iso3"))  # FRA
candidate.close()
```

Use an ordinary list or tuple to reuse declarations, and a function that returns a list when a reusable group takes parameters. Unpack or pass the list wherever you pass declarations.

```python
from resolvekit import Resolver
from resolvekit.capabilities import (
    Capability,
    ExactMatching,
    FullTextSearch,
    PreferTypes,
)


def strict_matching(*preferred: str) -> list[Capability]:
    return [ExactMatching(), FullTextSearch(), PreferTypes(preferred)]


resolver = Resolver.from_modules(
    module_ids=["geo.countries"], capabilities=strict_matching("geo.country")
)

print(resolver.profile.for_domain("geo").preferred_types)  # ('geo.country',)
resolver.close()
```

[Evaluate resolution](../evaluation.md) to compare a baseline and candidate on the same cases. [Rebuild a resolver from a recipe](rebuild-a-resolver.md) to save a selection alongside its source settings.
