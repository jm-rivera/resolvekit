from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from resolvekit import Resolver
from resolvekit._core.engine.multi_runner import MultiPackRunner
from resolvekit._core.model import ReasonCode, ResolutionResult, ResolutionStatus
from resolvekit.capabilities import (
    Capability,
    DefaultMatching,
    ExactMatching,
    Fail,
    PreferTypes,
)
from resolvekit.evals import (
    Ambiguous,
    Blocked,
    Case,
    Comparison,
    Dataset,
    IncompleteEvidenceError,
    InvalidInput,
    NoMatch,
    ParseCase,
    QualityError,
    Report,
    Resolved,
    Status,
    SuggestCase,
)
from tests.evals.conftest import RECORDS, companies


def test_same_accuracy_still_contains_a_regression():
    cases = [
        Case(
            "Aster Boats", expected="company/A17", id="alias", tags={"language": "en"}
        ),
        Case(
            "Astar Marine", expected="company/A17", id="typo", tags={"language": "en"}
        ),
        Case("Fern Tools", expected=NoMatch(), id="negative", tags={"language": "en"}),
    ]
    dataset = Dataset(pack_id="custom", cases=cases)
    with (
        companies() as baseline,
        companies(capabilities=[ExactMatching()]) as candidate,
    ):
        shipped = dataset.evaluate(baseline)
        proposed = Dataset(pack_id="custom", cases=reversed(cases)).evaluate(candidate)
    comparison = Comparison.from_reports(baseline=shipped, candidate=proposed)
    assert [row.case_id for row in comparison.changes] == ["alias", "typo", "negative"]
    assert (
        comparison.baseline.metrics.correct == comparison.candidate.metrics.correct == 2
    )
    assert [row.case_id for row in comparison.regressions] == ["typo"]
    assert [row.case_id for row in comparison.improvements] == ["negative"]
    assert comparison.baseline.metrics.false_assignments == 1
    assert comparison.candidate.metrics.false_abstentions == 1
    assert comparison.by("language")["en"].cases == 3
    with pytest.raises(QualityError, match="typo"):
        comparison.assert_no_regressions()
    with pytest.raises(
        QualityError, match=r"expected custom:company/A17\. Observed no_match"
    ):
        proposed.assert_passed()
    assert Report.model_validate_json(proposed.to_json(full=True)) == proposed
    assert "Aster" not in repr(proposed)
    assert "company/A17" not in comparison.to_json()
    paired = json.loads(comparison.to_json(full=True))
    assert set(paired) == {"baseline", "candidate"}
    loaded = Comparison.model_validate_json(json.dumps(paired))
    assert loaded.changes == comparison.changes
    with pytest.raises((AttributeError, ValueError)):
        loaded.changes = ()
    corrected = loaded.model_copy(update={"candidate": shipped})
    assert not corrected.regressions
    corrected.assert_no_regressions()
    with pytest.raises(QualityError, match="typo"):
        loaded.assert_no_regressions()

    # So does an answer that was missing and becomes a wrong one.
    ferns = [Case("Fern Tools", expected="company/A17", id="known miss")]
    ferns += [Case("Aster Boats", expected="company/A17", id="alias")]
    with (
        companies(capabilities=[ExactMatching()]) as baseline,
        companies() as candidate,
    ):
        worse = Dataset(pack_id="custom", cases=ferns).compare(
            baseline=baseline, candidate=candidate
        )
    assert worse.baseline.metrics.false_assignments == 0
    assert worse.candidate.metrics.false_assignments == 1
    with pytest.raises(QualityError, match="known miss"):
        worse.assert_no_regressions()

    # A comparison that holds all the rows again in its changes still loads.
    paired["changes"] = [c.model_dump(mode="json") for c in comparison.changes]
    assert Comparison.model_validate_json(json.dumps(paired)) == comparison
    paired["changes"][1]["kind"] = "unchanged"
    with pytest.raises(ValueError, match="paired changes differ"):
        Comparison.model_validate_json(json.dumps(paired))


def test_projection_and_raw_status_from_one_execution():
    checks = Dataset(
        pack_id="custom",
        cases=[
            Case(
                "Aster Boats",
                expected="company/A17",
                to="reg",
                expected_projection="777",
            )
        ],
    )
    with companies() as resolver:
        with patch.object(
            resolver._runner, "resolve", wraps=resolver._runner.resolve
        ) as run:
            report = checks.evaluate(resolver)
        assert run.call_count == 1
        assert resolver.resolve("Aster Boats", to="reg") == "777"
    report.assert_passed()
    assert report.rows[0].observed.projection == "777"
    assert report.rows[0].observed.identity == Resolved(
        pack_id="custom", entity_id="company/A17"
    )


def test_matched_quality_judges_the_entity_alone():
    checks = Dataset(
        pack_id="custom",
        cases=[
            Case(
                "Aster Boats", expected="company/A17", to="reg", expected_projection="x"
            )
        ],
    )
    with companies() as resolver:
        comparison = checks.compare(baseline=resolver, candidate=resolver)
    metrics = comparison.candidate.metrics
    assert (metrics.correct, metrics.false_assignments) == (0, 0)
    assert metrics.matched_quality == 1
    assert comparison.metrics.baseline_matched_quality == 1
    assert comparison.metrics.candidate_matched_quality == 1


def test_match_rules_reach_the_call_and_the_contract():
    twins = [
        {"key": "A", "name": "Twin", "kind": "company"},
        {"key": "B", "name": "Twin", "kind": "fund"},
    ]
    typo = Case("Astar Marine", expected=NoMatch(), min_tier="exact")
    tie = Case("Twin", expected="company/B", prefer_types=["fund"])
    with companies() as resolver:
        report = Dataset(cases=[typo]).evaluate(resolver)
    with Resolver.from_records(
        twins,
        id="key",
        name="name",
        entity_type="kind",
        namespace="company",
        cache=False,
        warm=False,
    ) as resolver:
        tied = Dataset(pack_id="custom", cases=[tie]).evaluate(resolver)
        with resolver.variant(capabilities=[PreferTypes("company")]) as preferring:
            Dataset(
                pack_id="custom",
                cases=[
                    tie,
                    Case("Twin", id="default", expected="company/A"),
                    Case("Twin", id="off", expected=Ambiguous(), prefer_types=None),
                ],
            ).evaluate(preferring).assert_passed()
    report.assert_passed()
    tied.assert_passed()
    assert Report.model_validate_json(tied.to_json(full=True)) == tied

    plain = Case("Astar Marine", expected=NoMatch())
    assert plain.id != typo.id
    unruled = Dataset(cases=[Case("x", expected=NoMatch(), id="a")])
    ruled = Dataset(cases=[Case("x", expected=NoMatch(), id="a", min_tier="fts")])
    assert unruled.contract.options != ruled.contract.options
    off = Dataset(cases=[Case("x", expected=NoMatch(), id="a", prefer_types=None)])
    with companies() as resolver:
        for other, name in ((ruled, "min_tier"), (off, "prefer_types")):
            with pytest.raises(IncompleteEvidenceError, match=rf"\({name} in .*'a'\)"):
                Comparison.from_reports(
                    baseline=unruled.evaluate(resolver),
                    candidate=other.evaluate(resolver),
                )
    assert Case("x", expected=NoMatch(), prefer_types="fund").id == (
        Case("x", expected=NoMatch(), prefer_types=["fund"]).id
    )
    # Turning the preference off is a rule of its own.
    assert Case("x", expected=NoMatch(), prefer_types=None).id != (
        Case("x", expected=NoMatch()).id
    )

    with pytest.raises(ValueError, match="min_tier"):
        Case("x", expected=NoMatch(), min_tier="fuzzy")
    with pytest.raises(ValueError, match="prefer_types"):
        Case("x", expected=NoMatch(), prefer_types=[])
    with pytest.raises(TypeError, match="prefer_types"):
        Case("x", expected=NoMatch(), prefer_types=3)
    with pytest.raises(TypeError, match="min_tier"):
        ParseCase("x", expected=[], min_tier="exact")
    with pytest.raises(TypeError, match="prefer_types"):
        SuggestCase("x", expected=[], prefer_types="fund")
    with pytest.raises(ValueError, match="entity_type"):
        SuggestCase("x", expected=[], entity_type=[])
    with pytest.raises(TypeError, match="entity_type"):
        SuggestCase("x", expected=[], entity_type=[3])
    with pytest.raises(ValueError, match="domain must name at least one"):
        Case("x", expected=NoMatch(), domain=[])


def test_no_match_discriminates_sentinel_and_invalid_inputs():
    checks = Dataset(
        cases=[
            Case(None, expected=InvalidInput()),
            Case(True, expected=InvalidInput()),
            Case(" ", expected=InvalidInput()),
            Case("unknown", expected=Blocked()),
            Case("weather balloon", expected=NoMatch()),
        ]
    )
    with companies() as resolver:
        report = checks.evaluate(resolver)
        discrepancy = Dataset(cases=[Case("unknown", expected=NoMatch())]).evaluate(
            resolver
        )
    report.assert_passed()
    assert [row.observed.status for row in report.rows] == [
        Status.INVALID_INPUT,
        Status.INVALID_INPUT,
        Status.INVALID_INPUT,
        Status.BLOCKED,
        Status.NO_MATCH,
    ]
    with pytest.raises(QualityError, match=r"expected no_match\. Observed blocked"):
        discrepancy.assert_passed()


def test_explicit_code_collision_preserves_its_entire_unranked_set():
    records = [
        {"key": f"{key:02}", "name": f"Item {key}", "reg": "007"} for key in range(13)
    ]
    gold = Resolved(pack_id="custom", entity_id="company/12")
    checks = Dataset(
        cases=[Case("007", from_system="reg", expected=Ambiguous(includes=[gold]))]
    )
    with Resolver.from_records(
        records,
        id="key",
        name="name",
        codes=["reg"],
        namespace="company",
        cache=False,
        warm=False,
    ) as resolver:
        report = checks.evaluate(resolver)
    report.assert_passed()
    observation = report.rows[0].observed
    assert observation.candidate_order == "unranked"
    assert len(observation.candidates) == 13
    assert gold in observation.candidates


def test_a_truncated_ambiguity_preview_cannot_disprove_membership():
    records = [{"key": f"{key:02}", "name": "Same Name"} for key in range(15)]
    with Resolver.from_records(
        records, id="key", name="name", namespace="company", cache=False, warm=False
    ) as resolver:
        raw = resolver.resolve("Same Name", to=None)
        visible = {item.entity_id for item in raw.candidates}
        tail = next(
            f"company/{row['key']}"
            for row in records
            if f"company/{row['key']}" not in visible
        )
        expected = Ambiguous(includes=[Resolved(pack_id="custom", entity_id=tail)])
        report = Dataset(
            cases=[Case("Same Name", expected=expected, id="tie")]
        ).evaluate(resolver)
    assert report.rows[0].passed is None
    with pytest.raises(IncompleteEvidenceError, match=r"tie.*preview"):
        report.assert_passed()


def test_missing_gold_and_engine_errors_are_independent():
    with companies() as resolver:
        missing = Dataset(
            pack_id="custom",
            cases=[
                Case("Aster Boats", expected="company/nonexistent", id="absent"),
            ],
        ).evaluate(resolver)
        with patch.object(
            resolver._runner, "resolve", side_effect=RuntimeError("private secret")
        ):
            failed = Dataset(
                cases=[Case("weather balloon", expected=NoMatch(), id="error")]
            ).evaluate(resolver)
    assert missing.rows[0].observed.status is Status.RESOLVED
    for printed in (missing, Comparison(baseline=missing, candidate=missing)):
        assert "company/nonexistent" in str(printed)
    with pytest.raises(IncompleteEvidenceError, match=r"absent.*gold entity"):
        missing.assert_passed()
    assert failed.rows[0].observed.status is Status.ERROR
    assert "private secret" in failed.to_json(full=True)
    assert "private secret" not in repr(failed)
    with pytest.raises(IncompleteEvidenceError, match=r"error.*private secret"):
        failed.assert_passed()
    comparison = Comparison(baseline=failed, candidate=failed)
    assert "private secret" in str(comparison)
    with pytest.raises(IncompleteEvidenceError, match=r"private secret"):
        comparison.assert_no_regressions()


def test_an_error_names_the_capability_that_failed():
    class Service(Capability):
        def match(self, question):
            if question.text == "France":
                return Fail("quota used up")
            raise OSError("no connection")

    with Resolver.auto(
        domains=["geo"], capabilities=[DefaultMatching(), Service()], warm=False
    ) as resolver:
        cases = [
            Case(text, id=text, expected=NoMatch()) for text in ("France", "Kenya")
        ]
        rows = Dataset(pack_id="geo", cases=cases).evaluate(resolver).rows
    for row, said in zip(rows, ("quota used up", "no connection"), strict=True):
        assert "'Service'" in row.reason
        assert said in row.reason


def test_failed_domain_leaves_the_case_unverified_despite_another_answer():
    from resolvekit._core.engine.interfaces import PipelineResult
    from resolvekit._core.model import EntityRecord
    from resolvekit._packs.geo import GeoPack
    from resolvekit._packs.org import OrgPack
    from tests.conftest import MockEntityStore

    org = EntityRecord(
        entity_id="org/1",
        canonical_name="Paris",
        canonical_name_norm="paris",
        entity_type="org.agreement",
    )
    runner = MultiPackRunner(
        packs={"geo": GeoPack(), "org": OrgPack()},
        stores={
            "geo": MockEntityStore(),
            "org": MockEntityStore(entities={"org/1": org}, names={"paris": ["org/1"]}),
        },
    )
    failed = PipelineResult(
        result=ResolutionResult(
            status=ResolutionStatus.ERROR, reasons=(ReasonCode.STORE_ERROR,)
        ),
        candidates=None,
    )
    with (
        Resolver(runner=runner, warm=False) as resolver,
        patch.object(runner._runners["geo"], "resolve_detailed", return_value=failed),
    ):
        expected = Resolved(pack_id="org", entity_id="org/1")
        checks = Dataset(cases=[Case("Paris", expected=expected, id="winner")])
        report = checks.evaluate(resolver)
    row = report.rows[0]
    assert row.observed.status is Status.ERROR
    assert row.observed.identity is None
    assert row.passed is None
    assert row.observed.pack_failures == (("geo", ("store_error",)),)
    with pytest.raises(IncompleteEvidenceError, match=r"winner.*geo.*store_error"):
        report.assert_passed()


def test_contract_and_provenance_reject_incomparable_or_empty_evidence(monkeypatch):
    case = Case("Aster Boats", expected="company/A17", tags={"language": "en"})
    edited = Case("Aster Boats", expected="company/B28", tags={"language": "en"})
    assert case.id == edited.id
    baseline = Dataset(pack_id="custom", cases=[case])
    candidate = Dataset(pack_id="custom", cases=[edited])
    with companies() as resolver:
        reports = {
            "baseline": baseline.evaluate(resolver),
            "candidate": candidate.evaluate(resolver),
        }
        with pytest.raises(IncompleteEvidenceError, match="labels"):
            Comparison.from_reports(**reports)
        payload = {
            name: report.model_dump(mode="json") for name, report in reports.items()
        }
        with pytest.raises(ValueError, match="labels"):
            Comparison.model_validate_json(json.dumps(payload))
        with pytest.raises(IncompleteEvidenceError, match="at least one expectation"):
            Dataset(cases=[]).evaluate(resolver).assert_passed()
        negative = Dataset(cases=[Case("Aster Boats", expected=NoMatch())])
        with pytest.raises(IncompleteEvidenceError, match="baseline success"):
            negative.compare(
                baseline=resolver, candidate=resolver
            ).assert_no_regressions()
        monkeypatch.setattr(Resolver, "fingerprint", lambda self: None)
        with pytest.raises(IncompleteEvidenceError, match="fingerprint"):
            baseline.evaluate(resolver).assert_passed()
    with pytest.raises(ValueError, match="duplicate case IDs"):
        Dataset(pack_id="custom", cases=[case, edited])
    with pytest.raises(ValueError, match="dataset-wide pack_id"):
        Dataset(cases=[case])


def test_expected_null_projection_requires_an_output():
    balloon = {"expected": NoMatch(), "expected_projection": None}
    with companies() as resolver:
        missing = Dataset(cases=[Case("weather balloon", **balloon)]).evaluate(resolver)
        report = Dataset(cases=[Case("weather balloon", to="reg", **balloon)]).evaluate(
            resolver
        )
    report.assert_passed()
    with pytest.raises(IncompleteEvidenceError, match="to="):
        missing.assert_passed()


def test_an_output_that_the_match_lacks_is_a_null_projection():
    records = [RECORDS[0], RECORDS[1] | {"reg": None}]
    expected = "company/B28"
    cases = [
        Case("Tern Tools", expected=expected, to="reg", expected_projection=None),
        Case(
            "Tern Tools",
            expected=expected,
            to="reg",
            expected_projection="888",
            id="wrong",
        ),
    ]
    with companies(records) as resolver:
        report = Dataset(pack_id="custom", cases=cases).evaluate(resolver)
    assert [row.passed for row in report.rows] == [True, False]


def test_override_of_public_resolution_is_not_graded_as_standard_dispatch():
    class FixedResolver(Resolver):
        def resolve(self, *args, **kwargs):
            return ResolutionResult(status=ResolutionStatus.NO_MATCH)

    with (
        companies() as original,
        FixedResolver(runner=original._runner, warm=False) as customized,
    ):
        report = Dataset(
            pack_id="custom",
            cases=[
                Case("Aster Boats", expected="company/A17"),
            ],
        ).evaluate(customized)
    assert report.rows[0].passed is None
    assert "standard Resolver.resolve" in report.rows[0].observed.error_detail


def test_tag_slices_preserve_scalar_types():
    checks = Dataset(
        pack_id="custom",
        cases=[
            Case(
                "Aster Boats", id="bool", expected="company/A17", tags={"label": False}
            ),
            Case("Aster Boats", id="int", expected="company/B28", tags={"label": 0}),
            Case(
                "Aster Boats", id="float", expected="company/A17", tags={"label": 0.0}
            ),
            Case(
                "Aster Boats", id="null", expected="company/A17", tags={"label": None}
            ),
            Case("Aster Boats", id="missing", expected="company/A17"),
        ],
    )
    with companies() as resolver:
        groups = checks.compare(baseline=resolver, candidate=resolver).by("label")
    assert len(groups) == 4
    assert [type(group.value) for group in groups] == [bool, int, float, type(None)]
    assert len(set(groups)) == 4
    assert all(group.metrics is groups[group.value] for group in groups)
    with pytest.raises(TypeError):
        dict(groups)
    with pytest.raises(KeyError):
        groups["0"]
    assert groups[False].baseline_success == 1
    assert groups[0].baseline_success == 0


def test_a_null_input_projects_to_none():
    checks = Dataset(
        cases=[
            Case(None, expected=InvalidInput(), to="reg", expected_projection=None),
        ]
    )
    with companies() as resolver:
        report = checks.evaluate(resolver)
    report.assert_passed()


def test_subclass_cannot_self_attest_an_unverified_resolver():
    class SelfAttestingResolver(Resolver):
        def fingerprint(self) -> str:
            return "custom-claim"

    with (
        companies() as original,
        SelfAttestingResolver(runner=original._runner, warm=False) as customized,
    ):
        report = Dataset(
            pack_id="custom",
            cases=[
                Case("Aster Boats", expected="company/A17"),
            ],
        ).evaluate(customized)
    assert report.resolver_id is None
    with pytest.raises(IncompleteEvidenceError, match="fingerprint"):
        report.assert_passed()


def test_real_catalogue_can_use_canonical_ids_without_a_namespace():
    from resolvekit.evals import SuggestCase

    union = Resolved(pack_id="geo", entity_id="EuropeanUnion")
    checks = Dataset(
        pack_id="geo",
        cases=[
            Case("European Union", expected="EuropeanUnion"),
            Case("EU", expected=union),
            SuggestCase("European Un", expected=[union], k=1, fuzzy="never"),
        ],
    )
    missing = Dataset(
        cases=[
            Case(
                "European Union",
                expected=Resolved(pack_id="geo", entity_id="EuropeanUnionTypo"),
            ),
        ]
    )
    with Resolver.from_modules(
        module_ids=["geo.continental_unions"], warm=False
    ) as resolver:
        report = checks.evaluate(resolver)
        missing_report = missing.evaluate(resolver)
    report.assert_passed()
    assert report.rows[0].observed.identity == report.rows[1].observed.identity == union
    assert report.rows[2].observed.suggestions[0].identity == union
    with pytest.raises(IncompleteEvidenceError, match=r"EuropeanUnionTypo.*absent"):
        missing_report.assert_passed()


@pytest.mark.parametrize("blank", ["", "  ", "\t"])
def test_blank_entity_ids_are_rejected(blank):
    with pytest.raises(ValueError, match="nonblank canonical entity ID"):
        Resolved(pack_id="geo", entity_id=blank)
    with pytest.raises(ValueError, match="nonblank canonical entity ID"):
        Case("European Union", expected=blank)


def test_invalid_projection_uses_the_same_dispatch_as_resolve():
    from resolvekit._core.errors import UnknownOutputError

    with companies() as resolver:
        with pytest.raises(UnknownOutputError) as error:
            resolver.resolve("Aster Boats", to="")
        report = Dataset(
            pack_id="custom",
            cases=[Case("Aster Boats", expected="company/A17", to="")],
        ).evaluate(resolver)
    assert report.rows[0].observed.error_detail == f"UnknownOutputError: {error.value}"
    with pytest.raises(IncompleteEvidenceError, match="projection"):
        report.assert_passed()
