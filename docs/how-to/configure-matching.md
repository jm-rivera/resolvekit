# Configure matching

Pass `capabilities` when you open a resolver to select the matching behavior for its domains. Omit the argument to use the pack defaults.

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

`close()` immediately rejects new queries. Running queries and background warm-up can finish after it returns. The last active operation closes application sources before releasing their stores. Calls waiting for an exhausted connection pool are cancelled. A borrowed store iterator keeps its files until you exhaust or close it. Deferred cleanup errors are logged so the running query keeps its result.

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

| Capability | Behavior |
| --- | --- |
| `ExactMatching()` | Look up stored codes, names, and aliases after normalizing the input. |
| `FullTextSearch()` | Retrieve candidates through the pack's full-text index. Explicit selection requires that index. |
| `FuzzyMatching()` | Enable the pack's approximate candidate retrieval and fuzzy reranking. Retrieval depends on the loaded data and indexes, and reranking requires candidates. |
| `DefaultMatching()` | Use each domain pack's standard matching selection. |
| `ConfidenceThreshold(value)` | Set a finite threshold from 0 to 1 for the ordinary decision after any pack early-accept rules. |

Exact matching applies the pack's normalization, context constraints, and decision policy. A stored alias can resolve, and multiple eligible entities for a code or name can still produce ambiguity. The candidate matching selection also governs linking after span detection in `parse()`. Explicit code lookup with `from_system=` uses the stored code index. `suggest()` uses its own prefix, token, and optional fuzzy retrieval over stored names.

## Set a threshold

Pair one threshold with a matching selection. To keep the default matchers, use `DefaultMatching()`.

```python
from resolvekit import Resolver
from resolvekit.capabilities import ConfidenceThreshold, DefaultMatching

resolver = Resolver.from_modules(
    module_ids=["geo.countries"],
    capabilities=[DefaultMatching(), ConfidenceThreshold(0.85)],
)

profile = resolver.profile.for_domain("geo")
print(profile.confidence_threshold, profile.score_basis)
resolver.close()
```

A threshold applies on the domain's score scale. Check `score_basis` and `early_accept` on the domain profile when comparing thresholds across packs.

## Select behavior for each domain

Declarations outside `ForDomain` apply to every selected domain. A scoped declaration contributes only to its named active domain. Supply a complete selection with at least one candidate generator for each active domain.

```python
from resolvekit import Resolver
from resolvekit.capabilities import (
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
)

resolver = Resolver.auto(
    domains=["geo", "org"],
    capabilities=[
        ForDomain("geo", [ExactMatching()]),
        ForDomain("org", [DefaultMatching(), ConfidenceThreshold(0.8)]),
    ],
)

print(resolver.profile.for_domain("geo").fuzzy_retrieval.enabled)  # False
resolver.close()
```

Use domain names such as `geo`, `org`, or `custom` in `ForDomain`. If a global and scoped declaration set the same feature or threshold for one domain, opening raises an error. For example, `[DefaultMatching(), ForDomain("geo", [ExactMatching()])]` declares exact matching twice for Geo. A global `DefaultMatching()` plus a scoped threshold is valid when that domain supports the threshold.

## Inspect and compare selections

`resolver.capabilities` contains the frozen declarations. `resolver.profile` describes the effective configuration without loading additional indexes. Each feature reports whether the pack supports it, whether the selected data make it available, whether it is enabled, and why. Use `profile.for_domain(domain)` for domain-specific matching, thresholds, and code systems.

A variant opens an independent resolver over the same selected catalogue and overlays. Pass its full replacement selection. Closing the original leaves the variant's stores and caches available.

```python
from resolvekit import Resolver
from resolvekit.capabilities import ExactMatching

baseline = Resolver.from_modules(module_ids=["geo.countries"])
candidate = baseline.variant(capabilities=[ExactMatching()])
baseline.close()

print(candidate.resolve("France", to="iso3"))  # FRA
candidate.close()
```

Use an ordinary list or tuple to reuse declarations across trials. For a threshold sweep, keep shared matchers in one list and append a single threshold to each selection.

```python
from resolvekit import Resolver
from resolvekit.capabilities import ConfidenceThreshold, DefaultMatching

matching = [DefaultMatching()]
baseline = Resolver.from_modules(module_ids=["geo.countries"], capabilities=matching)
candidate = baseline.variant(capabilities=[*matching, ConfidenceThreshold(0.85)])

print(candidate.profile.for_domain("geo").confidence_threshold)  # 0.85
candidate.close()
baseline.close()
```

Use a function that returns a list when a reusable group takes parameters. Unpack or pass the list wherever you pass declarations.

```python
from resolvekit import Resolver
from resolvekit.capabilities import (
    Capability,
    ConfidenceThreshold,
    ExactMatching,
    FullTextSearch,
)


def strict_matching(threshold: float) -> list[Capability]:
    return [ExactMatching(), FullTextSearch(), ConfidenceThreshold(threshold)]


resolver = Resolver.from_modules(
    module_ids=["geo.countries"], capabilities=strict_matching(0.9)
)

print(resolver.profile.for_domain("geo").confidence_threshold)  # 0.9
resolver.close()
```

[Evaluate resolution](../evaluation.md) to compare a baseline and candidate on the same cases. [Rebuild a resolver from a recipe](rebuild-a-resolver.md) to save a selection alongside its source settings.


## Add a source for company registration codes

Suppose a feed writes registration numbers as `reg:777` but the catalogue stores `777`. A Custom source can contribute exact code evidence alongside the existing matchers. The pack still scores the candidates, applies constraints and decides whether to abstain.

```python
from resolvekit import Resolver
from resolvekit.capabilities import DefaultMatching, SourceCapability
from resolvekit.extensions import CandidateEvidence, CandidateSource, GenerationContext


class RegistrationPrefix(CandidateSource):
    @property
    def name(self) -> str:
        return "registration-prefix"

    def supports(self, domain_pack_id: str) -> bool:
        return domain_pack_id == "custom"

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        if not ctx.text_norm.startswith("reg:"):
            return []
        code = ctx.text_norm.removeprefix("reg:")
        ids = ctx.store.lookup_code("reg", code)
        if len(ids) > ctx.budget:
            ctx.mark_incomplete()
        return [
            CandidateEvidence(
                entity_id=entity_id, source_name=self.name,
                matched_field="code.reg", matched_value=code,
                raw_score=1.0, rank=rank,
            )
            for rank, entity_id in enumerate(ids[:ctx.budget], start=1)
        ]


prefix = SourceCapability(
    id="warehouse.registration_prefix", version="1", domain="custom",
    requires_code_system="reg", provides="exact_code",
    factory=RegistrationPrefix, implementation="warehouse-prefix-v1",
)

companies = [{"key": "A17", "name": "Aster Marine", "reg": "777"}]
with Resolver.from_records(
    companies, name="name", id="key", codes=["reg"],
    capabilities=[DefaultMatching(), prefix],
) as resolver:
    assert resolver.resolve_id("reg:777") == "custom/A17"
```

Use a fresh source instance for each open. If you declare nonempty `parameters`, the factory receives a private copy of that JSON mapping. If you omit them or declare an empty mapping, the factory takes no arguments. A source must mark evidence incomplete whenever a budget or another limit hides possible exact matches. Strict evaluation rejects an incomplete decision.

The implementation identifier is a commitment by the author. Change it whenever code or external dependencies can change decisions. Without it, you can explore the source locally but cannot certify a run. Reopening serialized declarations requires a trusted binding, for example `Resolver.from_bundle(path, extensions=[prefix])`. The loader checks the descriptor before calling the factory. Recipes and bundles contain no executable extension code.
