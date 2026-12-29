# How to match with your own function

Write a function that takes a list of texts and returns matches, and wrap it in `Matcher`. ResolveKit looks the answers up in the loaded data and combines them with its own matching. The function can apply a rule, call a service or search an index of embeddings. `resolve()`, `bulk()`, `parse()` and `parse_bulk()` use it, and so do the methods built on them. `suggest()`, `snap()` and lookups with `from_system=` do not.

The examples on this page build on each other. Run them in order.

## Apply a rule

Suppose a ledger writes companies as `reg:777`, where 777 is a registration number that your data holds:

```python
from resolvekit import Resolver
from resolvekit.capabilities import DefaultMatching, Match, Matcher


def registration(texts: list[str]) -> dict[str, list[Match]]:
    return {
        text: [Match(code=("reg", text[4:]))]
        for text in texts
        if text.lower().startswith("reg:")
    }


rule = Matcher("registration", registration, evidence="exact", version="1")
companies = [{"key": "A17", "name": "Aster Marine", "reg": "777"}]

with Resolver.from_records(
    companies,
    name="name",
    id="key",
    codes=["reg"],
    capabilities=[DefaultMatching(), rule],
) as resolver:
    result = resolver.resolve("reg:777")
    print(result.entity_id, result.confidence)  # custom/A17 0.95
    print(result.match_tier, result.reasons[0])  # exact_code matcher_exact
```

A matcher adds to the built-in matching, so select `DefaultMatching()` or another built-in capability beside it.

The function receives distinct texts as typed, at most `batch_size` at a time (256 by default). It returns a dictionary from text to a list of matches. Leave out a text that it cannot place. It must be an ordinary function, because async functions raise `TypeError` when the resolver opens.

Each `Match` sets exactly one of these:

- `id`, the full entity ID, such as `"country/KEN"`
- `code`, a code system and a value, such as `("iso3", "KEN")`
- `name`, a stored name of the entity

A code system that no loaded domain has raises `UnknownCodeSystemError`.

## Ask a register over HTTP

This function sends each batch to an internal service, which answers with a country code or an organization name:

```python
import httpx

with httpx.Client(base_url="https://register.internal", timeout=5) as client:

    def register(texts: list[str]) -> dict[str, list[Match]]:
        response = client.post("/lookup", json={"names": texts})
        response.raise_for_status()
        found = {}
        for row in response.json():
            if row.get("iso3"):
                found[row["query"]] = [Match(code=("iso3", row["iso3"]))]
            elif row.get("name"):
                found[row["query"]] = [Match(name=row["name"])]
        return found

    with Resolver.auto(
        domains=["geo", "org"],
        capabilities=[
            DefaultMatching(),
            Matcher("register", register, evidence="exact"),
        ],
    ) as resolver:
        print(resolver.resolve_id("KE-77-X"))  # country/KEN
        print(resolver.resolve_id("WB-1"))  # dc/s/WorldBank
```

You open and close the client. Set its timeout too, because ResolveKit cannot interrupt a function that is running. A `timeout=` on `resolve()` or `parse()` includes the time spent in the function, but takes effect only after the function returns. `parse()` keeps the links made from replies that arrived in time, and lists the undecided mentions in `dropped_spans` with the reason `lookup_failed`. `bulk(timeout=)` counts that time too. The resolver's `default_timeout`, which `bulk()` applies to each row, does not.

ResolveKit does not retry. If the function raises an error or returns something invalid, the error is logged and the call continues as follows:

- `resolve()` returns a result with the status `error` and the reason `matcher_failed`. It raises `ResolutionError` if you asked for an output such as `to="iso3"`, and so does `resolve_id()`.
- `bulk()` marks every row whose text was in the failed batch as an error, and [`on_error=`](../reference/api.md#bulk) decides what happens next. By default it raises `ResolutionError`.
- `parse()` and `parse_bulk()` move the affected mentions to `dropped_spans` with the reason `matcher_failed`, and warn once with their number.

The hint of a raised `ResolutionError` names the matcher that caused it, and `result.explain()` lists what each matcher answered. If an answer names an entity that is not in the loaded data, both show the ID, code or name it gave. For an invalid reply, the log gives the kind of fault and a count, without the texts. An error raised by your own function is logged with its message and traceback, which can contain texts.

A repeated `resolve()` with the same options uses the resolver's cache, so its text is not sent again while the answer is cached. Each call to `bulk()`, `parse()` or `parse_bulk()` sends its texts again, once per call. Failed texts are not cached.

## Suggest matches from embeddings

`Resolver.names()` lists the stored names with their entity IDs. Embed them once, then compare each new text with the index. In this example `embed` is your own function, which returns an array with one unit vector per text:

```python
from my_model import embed

base = Resolver.auto(domains=["org"])
rows = list(base.names(domain="org"))  # (name, entity ID)
index = embed([name for name, _ in rows])


def similar(texts: list[str]) -> dict[str, list[Match]]:
    found = {}
    for text, scores in zip(texts, embed(texts) @ index.T, strict=True):
        best = int(scores.argmax())
        score = min(max(float(scores[best]), 0.0), 1.0)
        found[text] = [Match(id=rows[best][1], score=score)]
    return found


embeddings = Matcher(
    "org-embeddings",
    similar,
    evidence="inexact",
    accept_from=0.82,
    version="model-3/2026-12",
)
resolver = base.variant(capabilities=[*base.capabilities, embeddings])
print(resolver.bulk(values=["the lender on H Street"], to="name"))  # ['World Bank']
print(resolver.resolve("the lender on H Street").match_tier)  # suggested
resolver.close()
base.close()
```

The index holds the names that were loaded when you built it. If you also use [`augment()`](bring-your-own-data.md), call it first and build the index from the resolver it returns. Rebuild the index after each later `augment()`.

### Choose `accept_from`

`accept_from` is the lowest score at which a suggestion can become the result. The right value depends on the model, so 0.82 is only an example. Run the function on texts whose answers you know, including texts that should match nothing, and pick a value that keeps out the wrong answers. [Evaluate resolution](../evaluation.md) shows how to compare two settings on the same cases.

A nearest-neighbour search always finds something. Two checks remove many of its wrong answers. Leave out short texts such as "MIN", which carry too little meaning to place. Also leave out a text when the best score is close to the best score of another entity. Compare entities, because one entity can have several similar names:

```python
import numpy as np

entity_ids = np.array([entity_id for _, entity_id in rows])


def similar_with_checks(texts: list[str]) -> dict[str, list[Match]]:
    found = {}
    for text, scores in zip(texts, embed(texts) @ index.T, strict=True):
        best = int(scores.argmax())
        runner_up = scores[entity_ids != entity_ids[best]].max()
        if len(text) < 5 or scores[best] - runner_up < 0.05:
            continue
        score = min(max(float(scores[best]), 0.0), 1.0)
        found[text] = [Match(id=rows[best][1], score=score)]
    return found


print(list(similar_with_checks(["the lender on H Street"])))  # ['the lender on H Street']
print(similar_with_checks(["MIN", "the regional lender"]))  # {}
```

Choose the length and the margin on the same known texts. To let a reviewer pick between two close entities, return both. The result is then ambiguous if both reach `accept_from`.

## Exact or inexact

Use `evidence="exact"` when an answer is certain, as with a register or a rule. Its matches take no score. The function is asked about every text, and its answers have a confidence of 0.95 and the tier `exact_code` or `exact_name`. If built-in matching finds the same entity with a higher confidence, the result keeps the higher one. Exact answers pass `min_tier="exact"` and can go into a crosswalk.

Use `evidence="inexact"` when an answer is a suggestion. Every match needs a score from 0 to 1. A score outside that range raises `ValueError` in your function, so clip scores such as cosine similarity, as the example does. The function is asked only about texts that are not a stored name or code and that no exact matcher answered. An accepted suggestion has the tier `suggested`, and its confidence is the score, capped at 0.89. The resolver's confidence threshold does not apply to it.

No `min_tier` accepts a suggestion, so a call with `min_tier` does not ask inexact functions. In a [review](reconcile-a-column-with-review.md), suggestions always go to the review file, and `to_crosswalk()` never stores them without a decision.

## When answers disagree

A text is stored when exact matching finds it as a name or code of an entity that fits the call's filters.

| Your function returns | Built-in matching | Result |
| --- | --- | --- |
| One exact answer | Text not stored | The answer, even over a spelling correction |
| One exact answer | Text belongs to that entity, alone or with others | The answer |
| One exact answer | Text belongs to other entities | Ambiguous |
| Exact answers for several entities | Any | Ambiguous |
| One exact answer that is not in the loaded data | Text not stored | No match, reason `matcher_unknown_entity` |
| One exact answer that is not in the loaded data | Text stored | Ambiguous |
| One suggestion from `accept_from` up | No match | The suggestion |
| One suggestion from `accept_from` up | The same entity | The built-in result, unchanged |
| One suggestion from `accept_from` up | Another entity, or ambiguous | Ambiguous |
| Suggestions for several entities from `accept_from` up | No match | Ambiguous |
| One suggestion from `accept_from` up that is not in the loaded data | No match | No match, reason `matcher_unknown_entity` |
| One suggestion from `accept_from` up that is not in the loaded data | A match | Ambiguous |
| A suggestion below `accept_from` | Any | The built-in result, with the suggestion among its candidates |

An ambiguity that your function causes has the reason `matcher_conflict`, and `prefer_types` does not settle it. Its candidates are the entities that disagree and any weaker suggestions. If an answer gives a `name` that several entities share, `PreferTypes` and `prefer_types` choose between them as they do for typed text. If they do not settle the tie, the result is ambiguous.

If the call's filters exclude an exact answer, the result is the built-in one when the text is stored, and otherwise no match with the reason `filtered_by_constraint`. If they exclude every suggestion from `accept_from` up and nothing else matches, the reason is the same. To overrule a stored name in `bulk()`, use a [crosswalk](../reference/api.md#crosswalk).

## Use it in `parse()`

`parse()` finds mentions from the stored names, so your function cannot add new ones. It can settle or question what a mention means. An exact matcher is asked about every mention that passes the usual checks. An inexact one is asked about the mentions left without a link, even if their text is a stored name. These are often short abbreviations. A function that always answers can therefore link the wrong entity or make a mention ambiguous.

To keep suggestions out, skip the entities whose `resolution.match_tier` is `"suggested"`. A `confidence_threshold=` on the call applies to suggestions too. One below the threshold is ignored. Suggestions score at most 0.89, so above that threshold inexact matchers are not asked.

## Limit it to one domain

By default, answers are looked up in every loaded domain. Put the matcher in `ForDomain` to look them up in one. It is added to the matchers declared outside `ForDomain`, and does not replace them:

```python
from resolvekit.capabilities import ForDomain

with Resolver.auto(
    domains=["geo", "org"],
    capabilities=[DefaultMatching(), ForDomain("org", [embeddings])],
) as resolver:
    print(resolver.profile.for_domain("geo").matchers)  # ()
    print(resolver.profile.for_domain("org").matchers[0].name)  # org-embeddings
```

## Save and reopen

A recipe or a bundle stores the matcher's settings without its function. Pass the same matcher again when you open it:

```python
from resolvekit import ResolverSpec
from resolvekit.specs import RecordSource

spec = ResolverSpec(
    records=RecordSource("companies", id="key", name="name", codes=["reg"]),
    capabilities=[DefaultMatching(), rule],
)
saved = spec.model_dump_json()

with Resolver.from_spec(
    ResolverSpec.model_validate_json(saved),
    inputs={"companies": companies},
    matchers=[rule],
) as resolver:
    print(resolver.resolve_id("reg:777"))  # custom/A17
```

`Resolver.from_bundle(path, matchers=[...])` works the same way. Opening raises `MatcherBindingError`, also a `ValueError`, if a matcher is missing or if its settings differ from the saved ones.

Set `version` to identify the model, rules or data behind the function, and change it when they change. `fingerprint()` and `snapshot()` need it and raise `FingerprintError` without it, so a [bundle](deploy-a-resolver.md) needs it too.

## Next

- [`Matcher` reference](../reference/api.md#matcher) lists every argument and reason code.
- [Evaluate resolution](../evaluation.md) compares a resolver with and without your function.
