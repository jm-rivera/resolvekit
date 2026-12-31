import json

import pytest

from resolvekit import ResolverSpec
from resolvekit.capabilities import Capability, DefaultMatching, ExactMatching
from resolvekit.evals import (
    Case,
    Dataset,
    NoMatch,
    ParseCase,
    Report,
    Resolved,
    Span,
    SuggestCase,
)
from resolvekit.evals._cli import main
from resolvekit.specs import Modules, Overlay, RecordSource
from tests.evals.conftest import companies


def test_cli_gates_full_reports_and_rejects_redacted_summaries(tmp_path, capsys):
    dataset = Dataset(
        pack_id="custom",
        cases=[
            Case("Aster Boats", expected="company/A17", id="alias"),
            Case("Astar Marine", expected="company/A17", id="typo"),
            Case("Fern Tools", expected=NoMatch(), id="negative"),
        ],
    )
    baseline, candidate, summary = [
        tmp_path / f"{name}.json" for name in ("before", "after", "summary")
    ]
    with (
        companies() as before,
        companies(capabilities=[ExactMatching()]) as after,
    ):
        first = dataset.evaluate(before)
        second = dataset.evaluate(after)
    baseline.write_text(first.to_json(full=True))
    candidate.write_text(second.to_json(full=True))
    summary.write_text(second.to_json())
    assert main(["compare", str(baseline), str(candidate)]) == 1
    assert main(["check", str(candidate)]) == 1
    assert main(["check", str(summary)]) == 2
    assert main(["compare", str(candidate), str(summary)]) == 2
    assert main(["compare", str(baseline), str(baseline)]) == 0
    # A stable failure clears the regression gate but fails the quality gate.
    assert main(["check", str(baseline)]) == 1
    with pytest.raises(SystemExit, match="2"):
        main(["check", str(baseline), "--baseline", str(baseline)])
    assert "compare" in capsys.readouterr().err
    corrupted = first.model_copy(update={"rows": first.rows[:1]})
    summary.write_text(corrupted.to_json(full=True))
    assert main(["check", str(summary)]) == 2


def test_cli_run_uses_the_same_cases_and_does_not_replace_reports(
    tmp_path, monkeypatch
):
    from resolvekit.evals import _cli

    monkeypatch.setattr(_cli, "_resolver", lambda _: companies())
    labels = tmp_path / "labels.json"
    output = tmp_path / "run.json"
    labels.write_text(
        json.dumps(
            {
                "pack_id": "custom",
                "cases": [
                    {"input": "Aster Boats", "expected": "company/A17", "id": "alias"},
                    {
                        "input": "weather balloon",
                        "expected": {"kind": "no_match"},
                        "id": "negative",
                    },
                    {
                        "input": "Aster",
                        "expected": {"kind": "ambiguous"},
                        "id": "ambiguous",
                    },
                    {
                        "input": "Aster B",
                        "operation": "suggest",
                        "expected": [{"pack_id": "custom", "entity_id": "company/A17"}],
                        "k": 1,
                    },
                ],
            }
        )
    )
    command = ["run", str(labels), "--bundle", str(tmp_path), "--output", str(output)]
    assert main(command) == 0
    Report.model_validate_json(output.read_text()).assert_passed()
    assert main(command) == 2
    labels.write_text(json.dumps({"cases": [], "evaluators": ["anything.from_json"]}))
    assert main(["run", str(labels), "--bundle", str(tmp_path)]) == 2


def test_bundle_cli_uses_verified_resolver_without_mocks(tmp_path):

    labels = tmp_path / "labels.json"
    evidence = tmp_path / "report.json"
    bundle = tmp_path / "bundle"
    labels.write_text(
        json.dumps(
            {
                "pack_id": "custom",
                "cases": [
                    {"input": "Aster Boats", "expected": "company/A17"},
                    {"input": "weather balloon", "expected": {"kind": "no_match"}},
                ],
            }
        )
    )
    with companies() as resolver, resolver.snapshot() as snapshot:
        snapshot.export(bundle)
        expected_identity = snapshot.id
    assert (
        main(["run", str(labels), "--bundle", str(bundle), "--output", str(evidence)])
        == 0
    )
    assert main(["check", str(evidence)]) == 0
    report = Report.model_validate_json(evidence.read_text())
    assert expected_identity == report.resolver_id


class Register(Capability):
    version = "1"

    def match(self, question):
        return None


def test_cli_refuses_a_saved_capability(tmp_path, capsys):
    selection = [DefaultMatching(), Register()]
    labels = tmp_path / "labels.json"
    spec = tmp_path / "spec.json"
    bundle = tmp_path / "bundle"
    labels.write_text(json.dumps({"cases": []}))
    spec.write_text(
        ResolverSpec(sources=[Modules()], capabilities=selection).model_dump_json()
    )
    with companies(capabilities=selection) as resolver, resolver.snapshot() as snapshot:
        snapshot.export(bundle)
    for source in (["--spec", str(spec)], ["--bundle", str(bundle)]):
        assert main(["run", str(labels), *source]) == 2
        error = capsys.readouterr().err
        assert "'Register'" in error
        assert "Dataset.evaluate" in error


def test_cli_binds_recipe_tables(tmp_path, capsys):
    spec = tmp_path / "spec.json"
    labels = tmp_path / "labels.json"
    companies = tmp_path / "companies.csv"
    updates = tmp_path / "updates.jsonl"
    spec.write_text(
        ResolverSpec(
            sources=[
                RecordSource(
                    "companies", id="key", name="name", codes=["reg"], cache=False
                )
            ],
            overlays=[
                Overlay("updates", link_on=["reg"], add_aliases="alias", cache=False)
            ],
        ).model_dump_json()
    )
    labels.write_text(
        json.dumps(
            {
                "pack_id": "custom",
                "cases": [{"input": "Bluebird", "expected": "custom/0017"}],
            }
        )
    )
    companies.write_text("key,name,reg\n0017,Lunar Supply,R17\n")
    updates.write_text('{"reg": "R17", "alias": "Bluebird"}\n')
    command = ["run", str(labels), "--spec", str(spec)]
    first = ["--input", f"companies={companies}"]
    second = ["--input", f"updates={updates}"]
    output = tmp_path / "run.json"
    assert main([*command, *first, *second, "--output", str(output)]) == 0
    Report.model_validate_json(output.read_text()).assert_passed()
    capsys.readouterr()
    assert main([*command, *first]) == 2
    assert "updates" in capsys.readouterr().err
    for misused in (
        [*command, *first, "--input", f"updates={tmp_path / 'absent.csv'}"],
        [*command, *first, *first],
        [*command, "--input", "companies"],
        ["run", str(labels), "--bundle", str(tmp_path), *first],
    ):
        with pytest.raises(SystemExit) as stopped:
            main(misused)
        assert stopped.value.code == 2


def test_cli_rejects_an_edited_pass_claim(tmp_path):
    dataset = Dataset(cases=[Case("Aster Boats", expected=NoMatch(), id="incorrect")])
    with companies() as resolver:
        report = dataset.evaluate(resolver)
    edited = json.loads(report.to_json(full=True))
    edited["rows"][0]["passed"] = True
    edited["rows"][0]["issues"] = []
    output = tmp_path / "report.json"
    output.write_text(json.dumps(edited))
    assert main(["check", str(output)]) == 2


def test_json_labels_follow_python_numeric_and_id_validation(tmp_path):
    labels = tmp_path / "labels.json"
    output = tmp_path / "run.json"
    bundle = tmp_path / "bundle"
    resolve = {"input": "Aster Boats", "expected": "company/A17"}
    suggest = {"input": "Aster B", "expected": [], "operation": "suggest"}
    parse = {"input": "Aster Boats", "expected": [], "operation": "parse"}
    with companies() as resolver, resolver.snapshot() as snapshot:
        snapshot.export(bundle)

    rejected = [
        (
            {**resolve, "id": True},
            lambda: Case("Aster Boats", id=True, expected="company/A17"),
        ),
        (
            {**resolve, "id": 1.0},
            lambda: Case("Aster Boats", id=1.0, expected="company/A17"),
        ),
        (
            {**resolve, "min_tier": "fuzzy"},
            lambda: Case("Aster Boats", min_tier="fuzzy", expected="company/A17"),
        ),
        (
            {**parse, "min_tier": "exact"},
            None,
        ),
        (
            {**resolve, "timeout": True},
            lambda: Case("Aster Boats", timeout=True, expected="company/A17"),
        ),
        (
            {**parse, "min_score": "0.5"},
            lambda: ParseCase("Aster Boats", expected=[], min_score="0.5"),
        ),
        (
            {**parse, "min_score": True},
            lambda: ParseCase("Aster Boats", expected=[], min_score=True),
        ),
        (
            {**parse, "expected": [{"start": True, "end": 4}]},
            lambda: Span(start=True, end=4),
        ),
        (
            {**parse, "expected": [{"start": 0, "end": 4.0}]},
            lambda: Span(start=0, end=4.0),
        ),
        ({**suggest, "k": True}, lambda: SuggestCase("Aster B", expected=[], k=True)),
        (
            {**suggest, "top_k": "10"},
            lambda: SuggestCase("Aster B", expected=[], top_k="10"),
        ),
    ]
    command = ["run", str(labels), "--bundle", str(bundle), "--output", str(output)]
    for payload, python_case in rejected:
        if python_case is not None:
            with pytest.raises(ValueError):
                python_case()
        labels.write_text(json.dumps({"pack_id": "custom", "cases": [payload]}))
        assert main(command) == 2, payload
        assert not output.exists()

    labels.write_text(
        json.dumps(
            {
                "pack_id": "custom",
                "cases": [
                    {**resolve, "id": "0001", "timeout": 1},
                    {**resolve, "id": 1, "min_tier": "exact", "prefer_types": ["x"]},
                ],
            }
        )
    )
    assert main(command) == 0
    report = Report.model_validate_json(output.read_text())
    assert [row.case_id for row in report.rows] == ["0001", 1]
    assert "min_tier" in report.rows[1].request_evidence


def test_invalid_nested_labels_cannot_weaken_a_gate():
    item = {"pack_id": "custom", "entity_id": "company/A17"}
    for operation, label in [
        ("resolve", {"kind": "ambiguous", "includes": [item, item]}),
        ("resolve", {"kind": "ambiguous", "inlcudes": [item]}),
        ("parse", [{"start": 0, "end": 11, "identitty": item}]),
        ("suggest", [{**item, "extra": True}]),
    ]:
        row = {"operation": operation, "input": "Aster Boats", "expected": label}
        with pytest.raises(ValueError):
            Dataset.from_json(json.dumps({"cases": [row]}))


def test_from_json_builds_the_same_dataset_as_the_constructors():
    item = {"pack_id": "custom", "entity_id": "company/A17"}
    identity = Resolved(**item)
    shared = {
        "domain": ["custom"],
        "context": {"country": "FRA"},
        "timeout": 5,
        "tags": {"slice": "boats"},
    }
    # suggest() takes no context.
    unscoped = {key: value for key, value in shared.items() if key != "context"}
    document = {
        "pack_id": "custom",
        "cases": [
            {
                **shared,
                "input": "Aster Boats",
                "expected": "company/A17",
                "id": "scalar",
                "from_system": "reg",
                "to": "name",
                "expected_projection": "Aster Boats",
                "min_tier": "exact",
                "prefer_types": ["custom.company"],
            },
            {
                **shared,
                "operation": "parse",
                "input": "Aster Boats",
                "expected": [{"start": 0, "end": 11, "identity": item}],
                "min_score": 0.5,
                "nil": "ignore",
            },
            {
                **unscoped,
                "operation": "suggest",
                "input": "Aster",
                "expected": [item],
                "k": 2,
                "top_k": 3,
                "entity_type": "custom.company",
                "fuzzy": "never",
            },
        ],
    }
    expected = Dataset(
        pack_id="custom",
        cases=[
            Case(
                "Aster Boats",
                expected="company/A17",
                id="scalar",
                from_system="reg",
                to="name",
                expected_projection="Aster Boats",
                min_tier="exact",
                prefer_types=["custom.company"],
                **shared,
            ),
            ParseCase(
                "Aster Boats",
                expected=[Span(start=0, end=11, identity=identity)],
                min_score=0.5,
                nil="ignore",
                **shared,
            ),
            SuggestCase(
                "Aster",
                expected=[identity],
                k=2,
                top_k=3,
                entity_type="custom.company",
                fuzzy="never",
                **unscoped,
            ),
        ],
    )
    assert Dataset.from_json(json.dumps(document)) == expected
    assert Dataset.from_json(b'{"cases": []}') == Dataset(cases=[])


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "{}",
        '{"cases": [], "version": 2}',
        '{"cases": [{"input": "x"}]}',
        '{"cases": [{"input": "x", "expected": "a", "colour": "red"}]}',
        '{"cases": [{"operation": "snap", "input": "x", "expected": "a"}]}',
        '{"cases": [{"operation": "suggest", "input": "x", "expected": [], '
        '"context": {"country": "FR"}}]}',
    ],
)
def test_from_json_rejects_a_document_it_does_not_understand(text):
    with pytest.raises(ValueError):
        Dataset.from_json(text)


def test_from_json_names_the_row_that_is_wrong():
    rows = '{"input": "x", "expected": "a"}, {"input": "y"}'
    with pytest.raises(ValueError, match="case 1:"):
        Dataset.from_json(f'{{"cases": [{rows}]}}')
