# Evaluate resolution

Label each query with the decision you want. A resolved expectation uses a full
canonical entity ID and its resolver pack. Use a dataset-wide pack for short
string expectations, or use `Resolved(pack_id=..., entity_id=...)` per case.
Use the ID exactly as stored in the catalogue. For example, the Geo pack uses
`EuropeanUnion` for the European Union.

```python
from resolvekit import Resolver
from resolvekit.evals import Ambiguous, Case, Dataset, NoMatch

resolver = Resolver.from_records(
    [
        {"id": "A17", "name": "Aster Marine", "alias": ["Aster Boats", "Aster"]},
        {"id": "B28", "name": "Aster Tools", "alias": ["Aster"]},
    ],
    id="id",
    name="name",
    aliases="alias",
    namespace="company",
)
checks = Dataset(pack_id="custom", cases=[
    Case("Aster Boats", id="alias", expected="company/A17"),
    Case("Aster", id="ambiguous", expected=Ambiguous()),
    Case("weather balloon", id="negative", expected=NoMatch()),
])

report = checks.evaluate(resolver)
print(report)
report.assert_passed()
```

`Ambiguous(includes=[...])` also requires the specified qualified candidates.
`NoMatch()` requires a genuine abstention. Label invalid inputs with
`InvalidInput()` and blocked sentinels with `Blocked()`. To check a projected
value alongside a raw decision, set `Case(to="reg", expected_projection="777")`.
A case with an `expected_projection` needs `to`.

`Case` also takes `min_tier` and `prefer_types`, with the same values as
`Resolver.resolve`, so that a case runs as your pipeline does. They are saved
in reports, and two reports are comparable only if their cases set the same
rules. When `prefer_types` is omitted, the resolver's `PreferTypes` applies, and
`None` turns it off. `ParseCase` and `SuggestCase` do not accept them. `SuggestCase`
also takes no `context`, as `Resolver.suggest` takes none.

For eager pandas or Polars labels, use `Dataset.from_dataframe` with the names
of the `id`, `input` and `expected` columns. An optional `status` column supports
`resolved`, `ambiguous`, `no_match`, `invalid_input` and `blocked`. For
ambiguous rows, leave the target empty to check the status alone or supply a
list of qualified identity structs with `pack_id` and `entity_id` keys. Use
`pack_id` for one literal pack or `pack_column` for per-row packs. Column names
mapped through `context`, `from_system`, `min_tier` or `prefer_types` affect the
request. A `prefer_types` cell holds one type or a list of types, and an empty
cell uses the resolver's preference. Columns listed
under `tags` are available as independent comparison slices.

Compare the baseline and the candidate on the same labels and rules.

```python
from resolvekit.capabilities import ExactMatching

proposed = resolver.variant(capabilities=[ExactMatching()])
comparison = checks.compare(baseline=resolver, candidate=proposed)
print(comparison)
comparison.assert_no_regressions()
comparison.candidate.assert_passed()
```

The regression gate requires a baseline success. It fails if a case that passed
now fails, or if a case without an answer now gets a wrong one. A separate assertion requires all candidate cases to pass. If every
case of the baseline or of the candidate failed with an error, `print(comparison)`
gives the first error. The exceptions of both assertions give the error of each
case that failed.
`print(report)` and `print(comparison)` list the expected IDs that the data lacks.
Both gates refuse such a report.
Both gates require verified provenance and complete observations.
`matched_quality` is the share of resolved cases whose entity is the expected
one. A wrong projection or a failed evaluator does not change it. `summary()` and
`to_json()` omit original queries, identities and exception details.
`to_pandas()`, `to_polars()` and `to_json(full=True)` export local row evidence.

A full comparison stores the baseline and candidate reports once. Load it with
`Comparison.model_validate_json()`. The `changes` view pairs matching case IDs
in baseline order. Older exports with explicit changes are checked against
both reports when loaded.

Use `comparison.by("language")["en"]` for a single tag value or iterate the
groups to export all values. Each group exposes its original `value` and
`metrics`. A list of records preserves distinct values such as `False`, `0`
and `0.0`, which would collide as Python dictionary keys. Cases missing the tag
are omitted. An explicit `None` has its own group.

```python
groups = comparison.by("language")
rows = [{"language": group.value, **group.metrics.model_dump()} for group in groups]
```

## Parse spans and suggestions

Use original Python string offsets for `Span`, with an exclusive end. The
parser matches each label to at most one observation by offsets and qualified
identity. A span without an identity explicitly expects an emitted NIL
(`no_match`) span. Use `nil="ignore"` to omit NIL and ambiguous spans from both
detection and linking measurement. The report exposes micro-averaged detection and linking
precision, recall and F1, with counts for each denominator. An expected entity
that the catalogue lacks counts as a miss in parse and suggestion metrics, and
the report's gates still name it. Cases with incomplete evidence are left out
of these metrics.

```python
from resolvekit.evals import Dataset, ParseCase, Resolved, Span, SuggestCase

aster = Resolved(pack_id="custom", entity_id="company/A17")
checks = Dataset(cases=[
    ParseCase("😀 Aster Boats", expected=[Span(start=2, end=13, identity=aster)]),
    SuggestCase("Aster B", expected=[aster], k=1),
    SuggestCase("weather balloon", expected=[], fuzzy="never"),
])
report = checks.evaluate(resolver)
print(report.parse_metrics)
print(report.suggestion_metrics)
```

A positive suggestion case passes when a relevant identity appears within its
first `k` results. A negative case passes when the prefix yields no suggestions.
Suggestion metrics include success at each configured cutoff, mean reciprocal
rank, ranking-quality counts and false suggestions on negative prefixes.
`report.calibration` reports Brier score and calibration error over qualified
scalar assignments with verified calibrated probabilities.

`ParseCase(timeout=...)` sets a latency budget in seconds. The clock starts once the span index is built. Parsing stops at the deadline, keeps the spans linked so far and records a pack failure, which leaves the evidence incomplete. The report also flags a parse that finishes every span but runs over the budget. For `SuggestCase`, the timeout limits retrieval. A skipped search leaves the evidence incomplete even if an earlier stage found the expected entity. A completed search can run longer than the budget.

## Evaluate your own capabilities

An evaluation asks each [capability of your own](how-to/write-your-own-capability.md) about the lookup cases and the mentions in the parse cases in batches, before it grades any of them. `compare()` uses an answer for both resolvers when both have the same instance and the same data, and it is asked the same questions in one batch. `row.observed.capabilities` names the capabilities that answered a case, rejected it or failed on it. `report.capabilities` gives the calls, questions (`texts`), reused answers and seconds of each one. A case with a `timeout` asks on its own, so its budget covers the same work as the public call. Suggestion cases ask only `rerank()`, each on its own. The report does not count those calls.

Set a `version` on every class. A resolver with an unversioned capability has no fingerprint, so its report cannot pass.

## Add a release condition

Use a versioned `Evaluator` to enforce an additional requirement. For example, a shipping integration might only accept a winning entity from its own catalogue.

```python
from resolvekit.evals import Case, Dataset, Evaluator

company_only = Evaluator(
    name="company-only",
    version="1",
    check=lambda case, observation: (
        observation.identity is not None
        and observation.identity.entity_id.startswith("company/")
    ),
)
checks = Dataset(
    pack_id="custom",
    cases=[Case("Aster Boats", id="alias", expected="company/A17")],
    evaluators=[company_only],
)
checks.evaluate(resolver).assert_passed()
```

A positive custom verdict cannot turn a failed label into a pass. A raised exception makes the observation incomplete. Change the evaluator version when its semantics change. Paired comparisons require compatible case IDs, labels, request options and evaluator versions.

## Command line

A dataset JSON file lists cases, with an optional dataset-wide `pack_id`.
A scalar case requires `input` and `expected`. Use a canonical ID string or an
object such as `{"kind": "no_match"}` for `expected`. Parse and suggestion rows
set `operation` to `"parse"` or `"suggest"` and supply a list of expected spans
or qualified identities. A scalar row can set `min_tier` and `prefer_types`,
for example `"prefer_types": ["org.institution"]`.
`"version": 1` names the format of the file and can be left out.
A row can also set the other keyword arguments of `Case`, `ParseCase` or
`SuggestCase`. An unknown field or operation raises `ValueError`.

```bash
python -m resolvekit.evals run labels.json --bundle ./candidate --output candidate.json
python -m resolvekit.evals compare baseline.json candidate.json
python -m resolvekit.evals check candidate.json
```

`compare` fails if a case that passed in the baseline fails in the candidate. It
allows cases that failed before, so use it to gate a release with known failures.
`check` fails if any case fails.

Use `--spec resolver.json` in place of `--bundle` to open a ResolverSpec.
If the recipe names input tables, bind each one to a CSV, JSON or JSONL file
with `--input name=path`, for example
`--input companies=companies.csv --input updates=updates.jsonl`.

The command line cannot open a recipe or bundle that has a capability of your own, because it cannot supply the class. Evaluate that resolver in Python.

Load the same file in Python with `Dataset.from_json`, which takes the text:

```python
from pathlib import Path

from resolvekit.evals import Dataset

checks = Dataset.from_json(Path("labels.json").read_bytes())
```

The file cannot name evaluators. Add them with
`Dataset(cases=checks.cases, pack_id=checks.pack_id, evaluators=[...])`.

The run command prints a redacted summary and writes full local evidence when
`--output` names a new file. Compare and check consume full evidence. A valid
run or successful gate exits with status 0. A quality failure in compare or
check exits with status 1. Invalid or incomplete evidence exits with status 2.

A full report records its format in `version`. A later version of resolvekit still opens and verifies the report, so you can keep it as a baseline. An earlier version refuses a report or dataset in a format that it does not know, and names the version.
