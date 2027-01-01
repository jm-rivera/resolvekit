# How to rerank candidates

Matching finds the records that a text may mean, and puts the best match first. A reranker improves on that with something you know: which countries you work in, what your users pick, or what a model thinks.

Write a [capability](write-your-own-capability.md) with a `rerank()` method. It receives a question and returns a score for each candidate.

```python
from resolvekit import Resolver
from resolvekit.capabilities import Capability, Match, Reject

OURS = {"country/COD", "country/NER", "country/SEN"}


class OurCountriesFirst(Capability):
    def rerank(self, question):
        return [c.entity_id in OURS for c in question.candidates]


with Resolver.auto(domains=["geo", "org"], capabilities=[OurCountriesFirst()]) as resolver:
    print([s.canonical_name for s in resolver.suggest("con", top_k=3)])
    # ['Democratic Republic of the Congo', 'Switzerland', 'Republic of the Congo']
```

The highest score comes first. Scores can be any numbers, or True and False. Equal scores change nothing, so the other countries stay in the order that matching gave them.

In `suggest()`, a score moves a candidate only among those that match the text equally well: a full name, the start of a name, or a name with the same number of wrong letters. "Belguim" still suggests Belgium first, although Belgium is not in `OURS`. In the other methods, a score cannot move a guess above an exact match.

### Use counts of clicks

A score outranks the order that matching gave, however small the difference. With raw counts, a country with 40 clicks that matched through an old name comes before one with 30 that matched through its usual name. `question.candidates` is in the order of matching, so take the place of each candidate into the score:

```python
from math import log1p

CLICKS = {"country/VEN": 40, "country/USA": 30}


class Clicks(Capability):
    def rerank(self, question):
        return [
            3 * log1p(CLICKS.get(c.entity_id, 0)) - place
            for place, c in enumerate(question.candidates)
        ]
```

A larger factor than 3 gives the clicks more weight. Choose it with your own search logs.

## Choose the answer

Scores put candidates in order. They do not choose the answer. "Congo" names two countries, so `resolve("Congo")` stays ambiguous until you return a `Match`:

```python
class OurCountries(Capability):
    def rerank(self, question):
        ours = [c for c in question.exact_matches if c.entity_id in OURS]
        if len(ours) == 1:
            return Match(id=ours[0].entity_id)
        return [c.entity_id in OURS for c in question.candidates]
```

`resolve("Congo")` now gives `country/COD`. The result has the tier `suggested` and a score of at most 0.89, so a review still shows it to a person.

`question.exact_matches` holds the candidates that have the text as a full name. Choose among them unless you know more. "Nigera" is one letter away from both Niger and Nigeria, and that Niger is one of your countries does not make it the right one.

## What to return

| Return | Meaning |
| --- | --- |
| a score for each candidate | Order them, highest first. |
| `None` in place of a score | Take this candidate out. |
| `Match(id=..., reason=...)` | This candidate is the answer. The reason is optional, and `result.explain()` shows it. |
| `Reject(reason)` | None of the candidates is the answer. |
| `None` | No opinion. |

In `suggest()`, a `Match` comes first and a `Reject` leaves the list as it is.

With `on_ambiguous="best"`, your scores decide between exact matches. Between guesses at a misspelling, matching still decides, unless you return a `Match`.

If you take out the candidate that was the answer, the text has no match. If you take out all but one, the text stays ambiguous until you choose it.

## What you receive

| Field | Holds |
| --- | --- |
| `question.text` | the text as typed |
| `question.candidates` | what was found, with the candidates that may be the answer first |
| `question.exact_matches` | the candidates that have the text as a full name or a code |
| `question.answer` | the candidate that is the answer so far, or None |
| `question.context` | the filters and hints of the call or the row |
| `question.is_prefix` | True in `suggest()`, where the text may be half typed |

Each candidate has `entity_id`, `canonical_name`, `matched_name`, `entity_type`, `match_tier`, `score` and `entity`. `matched_name` is the name that the text matched: "Zairre" finds Democratic Republic of the Congo through "Zaire". `score` is None in `suggest()`. `entity` is the full record, and is read when you first use it.

You receive at most `candidate_limit` candidates (100), and every exact match. Set `candidate_limit` on your class to change that. In each domain, `suggest()` reads at most 500 entities with a word that starts with the text, and the misspelt names among the 100 closest, whatever the limit. Records added with `augment()` have their own 500. The candidates after the limit stay behind the others. If you take one out with `None`, those after the limit go too, except the answer so far (`question.answer`). A class that filters should set a high limit, such as 1,000. With a low one, `suggest()` can leave out allowed entities, or show others when you kept all that you received. In `parse()`, you receive only those candidates of your own `search()` that the result lists, which are at most ten.

## When you are asked

- `suggest()` asks about every text.
- `resolve()`, `bulk()` and `parse()` ask when something was found and no stored name or code, `match()` or type preference settles the text. `resolve("France")` does not ask, so a reranker alone cannot forbid a record. `match()` is asked about every text but does not see the record, so give it the names of the record and return `Reject()` for them. In the same class, return `None` for the record in `rerank()`, which leaves it out for misspelt names.
- `snap()`, lookups with `from_system=` and calls with `min_tier` do not ask.

A reranker cannot find a record that matching missed. Use `search()` for that.

## Use what you know about the caller

Declare the hints that you read. The caller passes them in `context`.

```python
class HomeFirst(Capability):
    """Put the agencies of the user's own country first."""

    hint_keys = frozenset({"home"})
    candidate_limit = 1000

    def rerank(self, question):
        home = question.context.hints.get("home")
        if home is None:
            return None
        return [f":{home}:" in c.entity_id for c in question.candidates]


with Resolver.auto(domains=["org"], capabilities=[HomeFirst()]) as resolver:
    context = {"hints": {"home": "NOR"}}
    print(resolver.suggest("ministry of f", context=context)[0].entity_id)
    # org/oecd:agency:NOR:13
```

Many agencies have a name that starts with "ministry of f", so this class asks for more than 100. The context of `suggest()` holds only hints. In `bulk()`, a pandas or Polars `Series` or a NumPy array gives one value for each row.

To choose between national agencies that share a name, you need no reranker: `resolve("Ministry of Finance", context={"country": "CZ"})` gives the Czech one.

## Use a model

Load the model in `open()`, and score many questions in one call with `rerank_bulk()`. It receives at most `batch_size` questions (256) and returns a dictionary from questions to answers. `bulk()` fills the batches with the rows that are open. A second call of `bulk()` asks about them again.

```python
from contextlib import contextmanager
from dataclasses import dataclass

from sentence_transformers import CrossEncoder


@dataclass(frozen=True)
class ModelOrder(Capability):
    model: str = "cross-encoder/ms-marco-MiniLM-L6-v2"
    candidate_limit = 10

    @contextmanager
    def open(self, catalogue):
        yield LoadedModel(CrossEncoder(self.model))


@dataclass(frozen=True, eq=False)
class LoadedModel(Capability):
    encoder: CrossEncoder

    def rerank_bulk(self, questions):
        whole = [q for q in questions if not q.is_prefix]
        pairs = [(q.text, c.canonical_name) for q in whole for c in q.candidates]
        if not pairs:
            return {}
        scores = iter(self.encoder.predict(pairs))
        return {q: [next(scores) for _ in q.candidates] for q in whole}
```

This class has no opinion in `suggest()`, where a model would run at every keystroke on words that are half typed. Settings such as `candidate_limit` belong on the class that you pass to the resolver.

A model that lists IDs in order, as a language model does, needs one more step:

```python
def scores_from(ids, question):
    place = {entity_id: -rank for rank, entity_id in enumerate(ids)}
    return [place.get(c.entity_id, -len(ids)) for c in question.candidates]
```

If you let a model choose with a threshold, test it on names that are not in your data. A model always finds a best candidate, also for a name that is in none of your records.

## Use several rerankers

All of them run, in the order of the list, and each receives what the one before it left. The last `Match` or `Reject` decides, and scores never change a decision. With `[ModelOrder(), OurCountriesFirst()]`, your countries come first and the model orders the rest.

A later reranker can check a choice:

```python
class NoParties(Capability):
    """Refuse a political party as an answer to a misspelt name."""

    def rerank(self, question):
        answer = question.answer
        if answer and answer.entity_type == "org.political_party":
            return Reject("political party")
```

## When a reranker fails

`suggest()` logs the error and shows the order that it had without rerankers. The log has the traceback of the first error of each class, and one line for each later one. If the `timeout` runs out before a reranker starts, the first order stands too, with a warning. ResolveKit cannot interrupt a reranker that is running: `suggest()` waits for it and uses its scores. Set a timeout on the client that calls your model, so that a slow service does not hold up the search box. In `resolve()`, `bulk()` and `parse()` the text gets an error, because answers would otherwise change when a service is down.

## Test a reranker

A question is an ordinary object, so a test needs no resolver:

```python
from resolvekit.capabilities import Question
from resolvekit.types import CandidateSummary, MatchTier

names = ["country/COG", "country/COD"]
found = [CandidateSummary(entity_id=i, match_tier=MatchTier.EXACT_NAME) for i in names]
question = Question("Congo", candidates=tuple(found))
assert OurCountries().rerank(question) == Match(id="country/COD")
```

`dataset.evaluate()` and `compare()` ask your rerankers too, so you can [measure what one changes](../evaluation.md).

## Next

- [Write your own capability](write-your-own-capability.md) covers settings, `open()`, saving and `ForDomain`.
- The [`Capability` reference](../reference/api.md#capability) lists every method and attribute.
