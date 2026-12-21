# Evaluate resolution

Label each query with the decision you want. A resolved expectation uses a full
canonical entity ID and its resolver pack. Use a dataset-wide pack for short
string expectations, or use `Resolved(pack_id=..., entity_id=...)` per case.

```python
from resolvekit.evals import Ambiguous, Case, Dataset, NoMatch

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
Omit `to` to check a resolver's configured default projection.

For eager pandas or Polars labels, use `Dataset.from_dataframe` with the names
of the `id`, `input` and `expected` columns. An optional `status` column supports
`resolved`, `ambiguous`, `no_match`, `invalid_input` and `blocked`. For
ambiguous rows, leave the target empty to check the status alone or supply a
list of qualified identity structs with `pack_id` and `entity_id` keys. Use
`pack_id` for one literal pack or `pack_column` for per-row packs. Column names
mapped through `context` or `from_system` affect the request. Columns listed
under `tags` are available as independent comparison slices.

Compare both arms on the same labels and rules.

```python
comparison = checks.compare(baseline=shipped, candidate=proposed)
print(comparison)
comparison.assert_no_regressions()
comparison.candidate.assert_passed()
```

The regression gate requires a baseline success and protects every previously
passing case. A separate assertion requires all candidate cases to pass.
Both gates require verified provenance and complete observations. Report
summaries omit original queries, identities and exception details.
`to_pandas()`, `to_polars()` and `to_json(full=True)` export local row evidence.
