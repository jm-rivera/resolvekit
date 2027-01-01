# How to write your own capability

A capability adds your own matching to a resolver. Write a class that inherits from `Capability` and give it one or more of these methods:

| Method | Answers | Asked about |
| --- | --- | --- |
| `match(question)` | Which entity the text names, for certain | Every text that is not blocklisted or a code given with `from_system=` |
| `search(question)` | Which entities the text may mean, with scores | Texts that are not a stored name or code as typed, and that no `match()` answered |
| `rerank(question)` | In which order to list the candidates, or which one is the answer | Texts that are still open and have candidates, and every text in `suggest()` |

ResolveKit looks each answer up in the loaded data, applies the filters of the row and combines it with its own matching. `resolve()`, `bulk()`, `parse()`, `parse_bulk()` and the methods built on them ask capabilities. `suggest()` asks only `rerank()`, and `snap()` asks none of them. Only a class with [`overrides_stored`](#add-settings) is asked about a code given with `from_system=`, or about a blocklisted text such as "unknown".

This page covers `match()` and `search()`. [Rerank candidates](rerank-candidates.md) covers `rerank()`.

The examples on this page build on each other. Run them in order.

## Apply a rule

Suppose project codes start with the ISO code of a country, as in `KEN-2024-17`:

```python
import re

from resolvekit import Resolver
from resolvekit.capabilities import Capability, Match, Reject


class ProjectCodes(Capability):
    """Read the country from a project code."""

    def match(self, question):
        found = re.fullmatch(r"([A-Z]{3})-\d{4}-\d+", question.text)
        if not found:
            return None
        if found[1] == "SUN":
            return Reject("retired in 1992")
        return Match(code=("iso3", found[1]))


with Resolver.auto(domains=["geo"], capabilities=[ProjectCodes()]) as resolver:
    print(resolver.resolve_id("KEN-2024-17"))  # country/KEN
    print(resolver.resolve_id("Kenya"))  # country/KEN
    result = resolver.resolve("SUN-1980-3")
    print(result.status, result.reasons[0])  # no_match capability_rejected
```

The list has no built-in matching method, so the resolver adds `DefaultMatching()`. To choose the built-in methods yourself, [list them beside your class](configure-matching.md).

`match()` returns one of these:

- `Match(...)` for the entity that the text names. Set one of `id`, such as `"country/KEN"`, `code`, such as `("iso3", "KEN")`, and `name`, a stored name of the entity.
- `Reject(reason)` if the text names no entity.
- `Fail(reason)` if you could not find out. See [When a method fails](#when-a-method-fails).
- `None` for no opinion.

A question has the `text`, the `context` of its row, and the `domains` in which the answer counts. Methods must be ordinary functions, because async ones raise `TypeError` when the resolver opens. A class that has none of the methods raises `TypeError` too, which catches a misspelt name.

## Add settings

Make the class a frozen dataclass. Its fields are its settings:

```python
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Reviewed(Capability):
    """Answers that a person has checked."""

    version = "2026-12"
    overrides_stored = True

    answers: Mapping[str, str]

    def match(self, question):
        if entity_id := self.answers.get(question.text):
            return Match(id=entity_id)
        return None


reviewed = Reviewed({"Congo": "country/COD"})
with Resolver.auto(domains=["geo"], capabilities=[reviewed]) as resolver:
    print(resolver.resolve_id("Congo"))  # country/COD
```

An answer from `match()` that contradicts a stored name gives an ambiguous result. With `overrides_stored = True`, the answers of the class win over stored names and over other capabilities. When such an answer names an entity that the call allows, the built-in matching is skipped, and `candidates` lists only that answer. Such a class is also asked about blocklisted texts, and about codes given with `from_system=`, whose system is in `question.from_system`. Set it only for answers that a person has checked. [`Corrections`](reconcile-a-column-with-review.md) is such a class, and reads its answers from a CSV. `Match(id=..., reason="...")` keeps the reason for `result.explain()`. An answer from `match()` passes every `min_tier`, `"exact"` too. If a model or a service can be wrong, return its answers from `search()`.

These class attributes describe the capability. Set them in the class body, without an annotation, so that they do not become fields:

| Attribute | Default | Meaning |
| --- | --- | --- |
| `name` | The class name | Identifies the capability in results, profiles and saved files. |
| `version` | `None` | Identifies the rules, model or data. Change it when they change. A [bundle](deploy-a-resolver.md) needs it. |
| `batch_size` | `256` | Most questions in one call of a `_bulk` method. |
| `candidate_limit` | `100` | Most inexact candidates that `rerank()` receives. |
| `hint_keys` | `frozenset()` | [Hints](#read-hints-from-the-context) that the class reads. |
| `overrides_stored` | `False` | Whether answers from `match()` win over stored names. |

## Search an index

An index has to be built from the loaded names, and kept while the resolver is open. Write `open()` as a context manager that yields the object that answers. The resolver enters it before it is returned to you, and leaves it when it closes:

```python
import os
from collections.abc import Sequence
from contextlib import contextmanager

import numpy as np

from my_model import embed  # returns an array with one unit vector for each text
from resolvekit.capabilities import Candidate, Catalogue


@dataclass(frozen=True)
class SemanticSearch(Capability):
    """Find the entities whose names have the nearest meaning."""

    name = "acme.semantic_search"
    version = "minilm-6"

    accept_from: float = 0.8

    @contextmanager
    def open(self, catalogue: Catalogue):
        rows = sorted(set(catalogue.names()))  # (name, entity ID)
        file = catalogue.cache_dir("minilm-6") / "vectors.npy"
        if not file.exists():
            part = file.with_name(f"{os.getpid()}.npy")
            np.save(part, embed([name for name, _ in rows]))
            part.replace(file)  # another process may write the same file
        ids = [entity_id for _, entity_id in rows]
        yield _Index(self.accept_from, ids, np.load(file))


@dataclass(frozen=True, eq=False)
class _Index(Capability):
    accept_from: float
    ids: Sequence[str]
    vectors: np.ndarray

    def search_bulk(self, questions):
        answers = {}
        texts = [question.text for question in questions]
        for question, scores in zip(questions, embed(texts) @ self.vectors.T, strict=True):
            best = np.argsort(scores)[::-1][:5]
            answers[question] = [
                Candidate(
                    id=self.ids[i],
                    score=float(scores[i].clip(0, 1)),
                    accept=bool(scores[i] >= self.accept_from),
                )
                for i in best
            ]
        return answers


search = SemanticSearch()
with Resolver.auto(domains=["org"], capabilities=[search]) as resolver:
    result = resolver.resolve("the lender on H Street")
    print(result.entity_id, result.match_tier)  # undata-geo/G00700300 suggested
```

A candidate is only listed in the result, unless you set `accept=True`. An accepted candidate can become the result. It then has the tier `suggested` and your score, up to 0.89. No `min_tier` accepts a suggestion, so a call with `min_tier` does not ask `search()`. In a [review](reconcile-a-column-with-review.md), suggestions always go to the review file.

`open()` receives a [`Catalogue`](../reference/api.md#catalogue) of the loaded records. `cache_dir()` returns a folder that depends on those records and on the names you pass, so another model or other data has a folder of its own. `variant()` and `augment()` return a new resolver, which calls `open()` again.

A search among many records should apply the filters of the row itself, because the nearest names may all be excluded. `catalogue.allowed(question)` returns the IDs that pass, or `None` if the row has no filter.

### Choose what to accept

The right threshold depends on the model, so 0.8 is only an example. Run the resolver on texts whose answers you know, including texts that should match nothing, and pick a value that keeps out the wrong answers. [Evaluate resolution](../evaluation.md) shows how to compare two settings on the same cases.

A nearest-neighbour search always finds something. Two checks remove many wrong answers. Accept nothing for short texts such as "MIN", which carry too little meaning to place. Accept nothing when the best score is close to that of another entity.

## Ask a service

Give a class the `_bulk` form of a method when one call can answer many texts. It receives a list of at most `batch_size` questions, and returns a dictionary from questions to answers. A question that you leave out counts as `None`. Write one form or the other: `match()` or `match_bulk()`, `search()` or `search_bulk()`, `rerank()` or `rerank_bulk()`. The resolver refuses to open if one class defines both forms of a method. The two forms can come from different classes: a base class whose `match_bulk()` calls `self.match()`, for example in several threads, works with a subclass that defines `match()`.

```python
import httpx


@dataclass(frozen=True)
class Register(Capability):
    """Ask the company register for the country of each name."""

    version = "2026-12"
    batch_size = 100

    url: str

    @contextmanager
    def open(self, catalogue):
        headers = {"Authorization": f"Bearer {os.environ['REGISTER_TOKEN']}"}
        with httpx.Client(base_url=self.url, headers=headers, timeout=5) as client:
            yield _Client(client)


@dataclass(frozen=True, eq=False)
class _Client(Capability):
    client: httpx.Client

    def match_bulk(self, questions):
        names = [question.text for question in questions]
        response = self.client.post("/lookup", json={"names": names})
        response.raise_for_status()
        return {
            question: Match(code=("iso3", row["iso3"]))
            for question, row in zip(questions, response.json(), strict=True)
            if row["iso3"]
        }
```

Read a secret inside `open()`, because fields are visible in the profile and in saved files. Set a timeout on the client. ResolveKit cannot interrupt a method that is running, so a `timeout=` on the call takes effect only after the method returns. The result of a call that ran out of time this way names the method in `result.explain().applied_rules`, and the log does too.

A resolver can be used from several threads, so the object that `open()` yields must allow that. A child process made by a fork calls `open()` itself on first use.

## Use the context of the row

The same text can mean different entities in different rows. This class reads the country of each row:

```python
import pandas as pd


class Government(Capability):
    """Read "the government" as the country of the row."""

    def match(self, question):
        country = question.context.country
        if country and question.text.lower() == "the government":
            return Match(code=("iso2", country))
        return None


with Resolver.auto(domains=["geo"], capabilities=[Government()]) as resolver:
    rows = resolver.bulk(
        ["the government", "the government"],
        context={"country": pd.Series(["KE", "GH"])},
    )
    print([row.entity_id for row in rows])  # ['country/KEN', 'country/GHA']
```

`context.country` is a two- or three-letter code in capitals. In `parse()`, the context is that of the call.

### Read hints from the context

Put keys that only your class reads under `hints`, and name them in `hint_keys`:

```python
class Ministries(Capability):
    """Read "the Ministry" by the sector of the row."""

    hint_keys = frozenset({"sector"})

    def match(self, question):
        names = {"health": "Ministry of Health", "education": "Ministry of Education"}
        sector = question.context.hints.get("sector")
        if question.text == "the Ministry" and sector in names:
            return Match(name=names[sector])
        return None


ministries = [
    {"id": "moh", "name": "Ministry of Health"},
    {"id": "moe", "name": "Ministry of Education"},
]
with Resolver.from_records(
    ministries, id="id", name="name", capabilities=[Ministries()]
) as resolver:
    context = {"hints": {"sector": "health"}}
    print(resolver.resolve_id("the Ministry", context=context))  # custom/moh
```

A hint that no capability names in `hint_keys` raises `UnknownContextKeyError`. A hint holds one text, number or boolean. In `bulk()`, a pandas or Polars `Series` or a NumPy array gives one value for each row, as for other keys.

## When a method is called again

The resolver keeps the results of the last 1,024 single calls, such as `resolve()`, so your class is not asked again for the same text and context. A failed call is not kept. `bulk()` and `parse()` ask on every call. If an answer can change while the resolver is open, open the resolver with `cache_size=0`, which keeps no results:

```python
resolver = Resolver.auto(domains=["geo"], capabilities=[ProjectCodes()], cache_size=0)
```

## When answers disagree

| Answers | Result |
| --- | --- |
| `match()` names an entity, and the text is not stored | That entity |
| `match()` names one of the entities that the stored name belongs to | That entity |
| `match()` names another entity than the stored name | Ambiguous |
| Two capabilities name different entities, or one of them rejects the text | Ambiguous |
| `match()` rejects the text, also a stored name | No match, reason `capability_rejected` |
| A class with `overrides_stored` names an entity or rejects the text | Its answer, unless another such class disagrees |
| `match()` names an entity that is not loaded, or not in the domain of its `ForDomain`, and the text is not stored | No match, reason `capability_unknown_entity` |
| `search()` accepts one entity, and built-in matching finds nothing | That entity, tier `suggested` |
| `search()` accepts several entities | Ambiguous |

If `search()` accepts another entity than an inexact built-in match, the result is ambiguous in this version. That rule may change in a later release. The order of the capabilities in the list does not affect these answers. [Rerankers](rerank-candidates.md#use-several-rerankers) run in the order of the list. An ambiguity that a capability causes has the reason `capability_conflict`. `result.explain().capability_answers` lists what each capability answered.

`on_ambiguous="best"` does not choose between capabilities. It gives no value if two of them name different entities with `match()`, if one rejects the text that another one answers, or if the two best suggestions of `search()` have equal scores. If one capability contradicts a stored name, and no other one answers, it takes the stored name.

If the filters of the row exclude the entity that `match()` names, the answer does not count, and a stored name can still match. If nothing else matches, the reason is `filtered_by_constraint`. For classes with `overrides_stored`, a stored name cannot match instead. If the filters exclude every entity that these classes name, the result is no match with that reason.

## When a method fails

An exception in `match()`, `search()` or `rerank()` fails that text. In a `_bulk` method it fails every text of the call. To fail one of them, return `Fail(reason)` for it. An answer with a code system that is not loaded also fails its text, for example `Match(code=("iso2", "KE"))` in a resolver with your own records only. ResolveKit does not retry, and a failed text does not fall back to built-in matching:

- `resolve()` returns a result with the status `error` and the reason `capability_failed`. It raises `ResolutionError` if you asked for an output such as `to="iso3"`, and so does `resolve_id()`. If your code raised an exception, it is the `__cause__` of the `ResolutionError`.
- `bulk()` treats the rows as errors, and [`on_error=`](../reference/api.md#bulk) decides what happens next.
- `parse()` and `parse_bulk()` move the mentions to `dropped_spans` with the reason `capability_failed`, and warn once with their number.

An answer of the wrong kind counts as a failure. The log and `result.explain()` say what was wrong, without the texts. The error that your own code raised is logged with its message and traceback, which can contain texts.

In `suggest()`, a reranker that fails changes nothing. The error is logged.

An error in `open()` is raised when the resolver opens.

## Use it in `parse()`

`parse()` finds mentions from the stored names, so a capability cannot add any. `parse()` does not find `KEN-2024-17` in a sentence. A capability can link a mention that `parse()` finds but cannot place, choose between entities that share a name, or reject the mention. That includes the [codes of two letters](extract-entities-from-text.md#codes) and the [names that agencies share](extract-entities-from-text.md#names-that-national-agencies-share), which `parse()` drops without an answer. A mention includes its article, so the text can be "the UK" where a table has "UK".

To keep suggestions out, skip the entities whose `resolution.match_tier` is `"suggested"`. A `min_score=` on the call applies to suggestions too.

## Limit it to one domain

By default, answers are looked up in every loaded domain. Put the capability in `ForDomain` to look them up in one:

```python
from resolvekit.capabilities import DefaultMatching, ForDomain

with Resolver.auto(
    domains=["geo", "org"],
    capabilities=[DefaultMatching(), ForDomain("geo", [ProjectCodes()])],
) as resolver:
    print(resolver.profile.for_domain("org").custom)  # ()
    print(resolver.profile.for_domain("geo").custom[0].name)  # ProjectCodes
```

A `Reject` counts in the same domain, also with `overrides_stored`, so a text that it rejects can still match in another one.

The UN, the EU, NATO and other bodies with member countries are records of `geo` that `domain="org"` [finds too](../explanation/entities-and-modules.md#org-organizational-entities). A call with `domain="org"` therefore also asks the capabilities in `ForDomain("geo", ...)`:

- An answer that names one of these bodies counts, and so does a `Reject`, which applies to the bodies only.
- An answer that names a country or another place counts as no opinion, because the call does not search for places. `catalogue.allowed(question)` leaves the places out.
- A `Fail` or an exception in `match()` or `search()` does not change a result that is a record of the `org` modules. Otherwise the result is an error with the reason `capability_failed`. `explain()` shows the failure in both cases. If `rerank()` fails, the result is always an error.

A capability in `ForDomain("org", ...)` can name and reject only records of the `org` modules. To name the UN, use `ForDomain("geo", ...)`, or leave `ForDomain` out.

## Save and reopen

A recipe or a bundle stores the name, the version and the settings of each capability. It does not store code, so pass the classes when you open it. `ResolverSpec` keeps only these settings of an object too, so `from_spec()` needs the class even if you have not saved the spec:

```python
from resolvekit import ResolverSpec
from resolvekit.specs import Modules

spec = ResolverSpec(sources=[Modules("geo.countries")], capabilities=[reviewed])
saved = spec.model_dump_json()

with Resolver.from_spec(
    ResolverSpec.model_validate_json(saved), capability_types=[Reviewed]
) as resolver:
    print(resolver.resolve_id("Congo"))  # country/COD
```

`Resolver.from_bundle(path, capability_types=[...])` works the same way. Opening raises `CapabilityBindingError` if a class is missing, if it does not accept the saved settings, or if its `version`, `hint_keys`, `candidate_limit` or `overrides_stored` differs from the saved one. You can pass classes that the file does not use.

A field can hold a live object such as a client, but that resolver cannot be saved and has no fingerprint. Fields must hold values that JSON can store for both, so an infinite number or NaN is refused too. A field of the capability with `init=False` is not saved, because the class computes it again. Annotate it as `object` if Pydantic does not know its type. Two different classes in one selection need different names. Keep an open client or an index in the object that `open()` yields.

## Test it

Call the method with a question of your own:

```python
from resolvekit.capabilities import Question

print(ProjectCodes().match(Question("KEN-2024-17")))
print(ProjectCodes().match(Question("Kenya")))  # None
```

## Next

- The [`Capability` reference](../reference/api.md#capability) lists every method, attribute and reason code.
- [Evaluate resolution](../evaluation.md) compares a resolver with and without your capability.
