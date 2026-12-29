"""Evaluation of resolvers with custom matchers."""

import time
from dataclasses import replace
from pathlib import Path

import pytest

from resolvekit import Resolver
from resolvekit.capabilities import (
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    Match,
    Matcher,
    Question,
)
from resolvekit.core.engine.multi_runner import MultiPackRunner
from resolvekit.core.model import ReasonCode
from resolvekit.evals import (
    Blocked,
    Case,
    Comparison,
    Dataset,
    InvalidInput,
    NoMatch,
    ParseCase,
    Report,
    Resolved,
    Span,
    Status,
    SuggestCase,
)
from tests.evals.conftest import companies

A17 = Resolved(pack_id="custom", entity_id="company/A17")
B28 = Resolved(pack_id="custom", entity_id="company/B28")


class Register:
    """Knows every text that starts with ``KX`` and records what it is asked."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.answer = A17.entity_id
        self.error: Exception | None = None

    def __call__(self, questions: list[Question]) -> list[list[Match]]:
        texts = [question.text for question in questions]
        self.calls.append(texts)
        if self.error is not None:
            raise self.error
        return [[Match(id=self.answer)] if t.startswith("KX") else [] for t in texts]


@pytest.fixture
def register():
    return Register()


@pytest.fixture
def matcher(register):
    return Matcher("register", register, evidence="exact", version="1")


def opened(matcher: Matcher, *matching):
    return companies(capabilities=[*(matching or [DefaultMatching()]), matcher])


def test_matchers_are_asked_in_batches_before_matching(register, matcher):
    cases = [Case(f"KX-{n}", expected=A17, id=n) for n in range(998)]
    cases += [
        Case("Tern Tools", expected=B28, id="stored"),
        Case("weather balloon", expected=NoMatch(), id="unknown"),
        # A repeated text is sent once, and the others are never sent.
        Case("KX-1", expected=A17, id="repeat"),
        Case("888", expected=B28, id="code", from_system="reg"),
        Case(" ", expected=InvalidInput(), id="blank"),
        Case(None, expected=InvalidInput(), id="null"),
        Case("n/a", expected=Blocked(), id="blocked"),
    ]
    with opened(matcher) as resolver:
        report = Dataset(cases=cases).evaluate(resolver)
    report.assert_passed()
    assert [len(texts) for texts in register.calls] == [256, 256, 256, 232]
    (use,) = report.matchers
    assert (use.name, use.calls, use.texts, use.reused) == ("register", 4, 1000, 0)
    used = {row.case_id for row in report.rows if row.observed.matchers}
    assert used == {*range(998), "repeat"}
    assert report.summary()["matchers"][0]["rows"] == 999
    assert Report.model_validate_json(report.to_json(full=True)) == report
    frame = report.to_pandas().set_index("case_id")
    assert frame.loc["repeat", "matchers"] == ["register"]


def test_an_evaluation_uses_its_own_answers_and_not_cached_ones(register, matcher):
    with opened(matcher) as resolver:
        assert resolver.resolve_id("KX-1") == A17.entity_id
        register.answer = B28.entity_id
        report = Dataset(cases=[Case("KX-1", expected=B28)]).evaluate(resolver)
    report.assert_passed()


def test_comparison_shares_the_answers_of_one_matcher_object(register, matcher):
    dataset = Dataset(
        cases=[
            Case("KX-1", expected=A17, id="known"),
            Case("Aster Marine", expected=A17, id="stored"),
        ]
    )
    with (
        opened(matcher) as baseline,
        opened(matcher, ExactMatching(), ConfidenceThreshold(0.5)) as candidate,
        candidate.snapshot() as snapshot,
        opened(replace(matcher, version="2")) as other,
    ):
        for arm in (candidate, snapshot):
            register.calls.clear()
            comparison = dataset.compare(baseline=baseline, candidate=arm)
            comparison.assert_no_regressions()
            assert register.calls == [["KX-1", "Aster Marine"]]
            (use,) = comparison.candidate.matchers
            assert (use.calls, use.texts, use.reused, use.seconds) == (0, 0, 2, 0)
            assert comparison.candidate.rows[0].observed.matchers == ("register",)
        register.calls.clear()
        dataset.compare(baseline=baseline, candidate=other)
        assert len(register.calls) == 2


def test_an_arm_with_another_batch_sends_all_of_it(register):
    def similar(questions):
        register.calls.append([question.text for question in questions])
        # The answer to a text depends on what else is asked.
        score = 0.8 if len(questions) == 1 else 0.6
        return [[Match(id=A17.entity_id, score=score)] for _ in questions]

    matcher = Matcher("model", similar, evidence="inexact", accept_from=0.7)
    records = [
        {"key": "A17", "name": "Aster Marine", "alias": "Aster Boats", "reg": "777"}
    ]
    selection = [DefaultMatching(), matcher]
    with (
        companies(capabilities=selection) as full,
        companies(records, capabilities=selection) as small,
    ):
        # Only the small catalogue lacks "Tern Tools".
        dataset = Dataset(
            cases=[
                Case("zzqx", expected=A17, id=1),
                Case("Tern Tools", expected=B28, id=2),
                Case("qqvx", expected=NoMatch(), id=3, min_tier="fts"),
            ]
        )
        compared = dataset.compare(baseline=full, candidate=small)
        assert register.calls == [["zzqx"], ["zzqx", "Tern Tools"]]
        alone = [dataset.evaluate(resolver) for resolver in (full, small)]
    for arm, report in zip((compared.baseline, compared.candidate), alone, strict=True):
        assert [row.observed for row in arm.rows] == [
            row.observed for row in report.rows
        ]


def test_a_failed_matcher_leaves_the_evidence_incomplete(register, matcher):
    register.error = ConnectionError("down")
    dataset = Dataset(cases=[Case("KX-1", expected=A17), Case("KX-2", expected=A17)])
    with opened(matcher) as baseline, opened(matcher) as candidate:
        comparison = dataset.compare(baseline=baseline, candidate=candidate)
    assert len(register.calls) == 2
    for report in (comparison.baseline, comparison.candidate):
        for row in report.rows:
            assert row.passed is None
            assert row.observed.status is Status.ERROR
            assert row.observed.reasons == ("matcher_failed",)
            assert row.observed.matchers == ("register",)


def test_a_failed_call_does_not_spoil_the_other_arm(register, matcher):
    def fail_once(questions):
        register.error = None if register.calls else ConnectionError("down")
        return register(questions)

    matcher = replace(matcher, function=fail_once)
    dataset = Dataset(cases=[Case("KX-1", expected=A17), Case("KX-2", expected=A17)])
    with opened(matcher) as baseline, opened(matcher) as candidate:
        comparison = dataset.compare(baseline=baseline, candidate=candidate)
    assert [row.passed for row in comparison.baseline.rows] == [None, None]
    assert [row.passed for row in comparison.candidate.rows] == [True, True]


def test_a_store_failure_is_reported_by_each_row(register, monkeypatch):
    matcher = Matcher("model", register, evidence="inexact", accept_from=0.7)

    stored_text = MultiPackRunner.stored_text
    reads = []

    def fail_twice(*args, **kwargs):
        reads.append(args)
        if len(reads) <= 2:
            raise OSError("disk")
        return stored_text(*args, **kwargs)

    monkeypatch.setattr(MultiPackRunner, "stored_text", fail_twice)
    dataset = Dataset(cases=[Case("KX-1", expected=A17), Case("KX-2", expected=A17)])
    with opened(matcher) as resolver:
        report = dataset.evaluate(resolver)
    assert [row.observed.status for row in report.rows] == [Status.ERROR] * 2
    # No row falls back to a call of its own.
    assert register.calls == []


def test_a_timed_case_pays_for_its_matchers(register):
    def slow(questions):
        time.sleep(0.6)
        return register(questions)

    matcher = Matcher("register", slow, evidence="exact")
    with opened(matcher) as resolver:
        # Build the indexes first, so that the budget covers one lookup.
        resolver.resolve("Aster Marine")
        report = Dataset(
            cases=[
                Case("KX-1", expected=A17, id="in time", timeout=5),
                Case("KX-1", expected=A17, id="late", timeout=0.5),
                mention("At Tern Tools", "Tern Tools", B28, id="parse", timeout=0.5),
                Case("KX-1", expected=A17, id="untimed"),
            ]
        ).evaluate(resolver)
    assert [row.passed for row in report.rows] == [True, None, None, True]
    # The register has no answer for "Tern Tools".
    named = [row.observed.matchers for row in report.rows]
    assert named == [("register",), ("register",), (), ("register",)]
    # Each timed case calls the function, as the public call does.
    assert report.matchers[0].calls == 4
    assert report.matchers[0].seconds >= 4 * 0.6


@pytest.mark.parametrize("method", ["stored_text", "_run"])
def test_built_in_lookups_are_charged_to_the_case(method, monkeypatch):
    """A case runs out of time when the public call does."""
    matcher = Matcher(
        "model",
        lambda asked: [[] for _ in asked],
        evidence="inexact",
        accept_from=0.7,
        version="1",
    )
    if method == "stored_text":
        case = Case("weather balloon", expected=NoMatch(), timeout=0.5)
    else:
        case = mention("Paid by Tern Tools", "Tern Tools", B28, timeout=0.5)
    built_in = getattr(MultiPackRunner, method)
    cold = [0.7]

    def slowly(*args, **kwargs):
        # Only the first call is slow, as when it fills a cache.
        time.sleep(cold.pop() if cold else 0)
        return built_in(*args, **kwargs)

    with companies(capabilities=[DefaultMatching(), matcher]) as resolver:
        Dataset(cases=[case]).evaluate(resolver).assert_passed()
        resolver.diagnostics.cache.clear()
        monkeypatch.setattr(MultiPackRunner, method, slowly)
        (row,) = Dataset(cases=[case]).evaluate(resolver).rows
        assert row.passed is None
        if method == "stored_text":
            assert row.observed.reasons == (ReasonCode.TIMEOUT,)


def mention(text: str, surface: str, identity: Resolved | None, **options):
    start = text.index(surface)
    span = Span(start=start, end=start + len(surface), identity=identity)
    return ParseCase(text, expected=[span], **options)


def test_mentions_of_all_parse_cases_share_batches():
    """The cases differ in every option that a parse case has."""
    calls = []

    def confirm(questions):
        calls.append(questions)
        return [[Match(name=question.text)] for question in questions]

    matcher = Matcher("register", confirm, evidence="exact", batch_size=128)
    records = [{"key": f"{n}", "name": f"Quilpen {n} Holdings"} for n in range(300)]
    options = [
        {},
        {"domain": "custom"},
        {"confidence_threshold": 0.5},
        {"context": {"languages": ["en"]}},
    ]
    cases = [
        mention(
            f"Paid by {record['name']} today",
            record["name"],
            Resolved(pack_id="custom", entity_id=f"company/{record['key']}"),
            id=f"{n}-{index}",
            **chosen,
        )
        for n, record in enumerate(records)
        for index, chosen in enumerate(options)
    ]
    cases += [
        Case(
            records[0]["name"],
            expected=Resolved(pack_id="custom", entity_id="company/0"),
            id="lookup",
        ),
        ParseCase("Nothing here", expected=[], id="none"),
        SuggestCase(
            "Quilpen 7 H",
            expected=[Resolved(pack_id="custom", entity_id="company/7")],
            id="suggest",
        ),
    ]
    with Resolver.from_records(
        records,
        id="key",
        name="name",
        namespace="company",
        capabilities=[DefaultMatching(), matcher],
        cache=False,
        warm=False,
    ) as resolver:
        report = Dataset(cases=cases).evaluate(resolver)
    assert all(row.passed for row in report.rows)
    # The lookup is sent first, and its text is not sent again as a mention. Only
    # the option that changes the context makes another question of a text.
    assert [len(asked) for asked in calls] == [1, 128, 128, 128, 128, 87]
    (use,) = report.matchers
    assert (use.calls, use.texts, use.reused) == (6, 600, 0)
    unmarked = {row.case_id for row in report.rows if not row.observed.matchers}
    assert unmarked == {"none", "suggest"}


def test_open_mentions_are_asked_together_and_shared_by_both_arms():
    calls = []
    agency = Resolved(pack_id="org", entity_id="org/oecd:agency:USA:1")

    def similar(questions):
        calls.append([question.text for question in questions])
        known = [Match(id=agency.entity_id, score=0.85)]
        return [known if question.text == "FK" else [] for question in questions]

    guess = Matcher("model", similar, evidence="inexact", accept_from=0.7)
    # Detection finds both short names, and built-in matching links neither.
    dataset = Dataset(
        cases=[
            mention("FK and others", "FK", agency, id=1, domain="org"),
            mention("Sent to AG", "AG", None, id=2, domain="org"),
            mention("Then FK again", "FK", agency, id=3, domain="org"),
        ]
    )
    selection = [DefaultMatching(), guess]
    with (
        Resolver.auto(domains=["org"], warm=False, capabilities=selection) as baseline,
        baseline.variant(capabilities=[*selection, ConfidenceThreshold(0.6)]) as other,
    ):
        comparison = dataset.compare(baseline=baseline, candidate=other)
    assert calls == [["FK", "AG"]]
    for report in (comparison.baseline, comparison.candidate):
        assert [row.passed for row in report.rows] == [True] * 3
        assert [row.observed.matchers for row in report.rows] == [
            ("model",),
            (),
            ("model",),
        ]
    (use,) = comparison.candidate.matchers
    assert (use.calls, use.texts, use.reused, use.seconds) == (0, 0, 2, 0)


def test_a_failed_batch_marks_only_the_parse_cases_that_need_it(register):
    def fail_on_tern(questions):
        texts = [question.text for question in questions]
        register.calls.append(texts)
        if "Tern Tools" in texts:
            raise ConnectionError("down")
        # No loaded domain has this code system, so the parse itself raises.
        unknown = [Match(code=("nope", "1"))]
        return [unknown if text == "Aster Boats" else [] for text in texts]

    matcher = Matcher("register", fail_on_tern, evidence="exact", batch_size=1)
    dataset = Dataset(
        cases=[
            mention("Paid by Aster Boats", "Aster Boats", A17, id="faulty"),
            mention("Paid by Aster Marine", "Aster Marine", A17, id="kept"),
            mention("Paid by Tern Tools", "Tern Tools", B28, id="lost"),
            # A case that cannot be parsed does not stop the others.
            mention("Aster Marine", "Aster Marine", A17, id="bad", domain="nowhere"),
        ]
    )
    with opened(matcher) as resolver, pytest.warns(UserWarning, match="matcher"):
        report = dataset.evaluate(resolver)
    rows = {row.case_id: row for row in report.rows}
    assert {key: row.passed for key, row in rows.items()} == {
        "faulty": None,
        "kept": True,
        "lost": None,
        "bad": None,
    }
    assert rows["lost"].observed.matchers == ("register",)
    assert rows["bad"].observed.status is Status.ERROR
    assert rows["faulty"].observed.status is Status.ERROR
    assert register.calls == [["Aster Boats"], ["Aster Marine"], ["Tern Tools"]]


def test_reports_without_matchers_keep_their_format():
    path = Path(__file__).parents[1] / "fixtures/evals/report_without_matchers.json"
    saved = path.read_text(encoding="utf-8")
    report = Report.model_validate_json(saved)
    # This also checks the evidence ID, which covers the whole report.
    report.assert_passed()
    assert report.to_json(full=True) == saved.rstrip("\n")
    assert "matchers" not in report.summary()
    Comparison.from_reports(baseline=report, candidate=report).assert_no_regressions()
