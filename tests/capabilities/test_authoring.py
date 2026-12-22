"""Pure capability composition and typed Custom source contributions."""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass

import pytest

from resolvekit import Resolver
from resolvekit.capabilities import (
    Capability,
    CompositeCapability,
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FullTextSearch,
    SourceCapability,
)
from resolvekit.capabilities._compiler import (
    DomainAvailability,
    compile_capabilities,
    freeze_capabilities,
)
from resolvekit.capabilities._wire import (
    bind_capabilities,
    decode_capabilities,
    encode_capabilities,
)
from resolvekit.core.engine.runner import PipelineRunner
from resolvekit.core.explain import MemoryTraceSink
from resolvekit.core.model import ReasonCode, ResolutionStatus
from resolvekit.extensions import (
    CandidateEvidence,
    CandidateSource,
    GenerationContext,
    MatchTier,
)
from resolvekit.packs.custom import GenericPack

_CUSTOM = {
    "custom": DomainAvailability(
        fts="available", code_systems=frozenset({"reg"}), code_systems_complete=True
    )
}


@dataclass(frozen=True)
class CompanyMatching(CompositeCapability):
    threshold: float

    def expand(self) -> tuple[Capability, ...]:
        return ExactMatching(), FullTextSearch(), ConfidenceThreshold(self.threshold)


def test_composite_provenance_and_canonical_execution():
    recipe = (CompanyMatching(0.9),)
    expanded = CompanyMatching(0.9).expand()
    compiled = compile_capabilities(recipe, _CUSTOM)
    assert compiled.identity == compile_capabilities(expanded, _CUSTOM).identity
    assert compiled.profile.for_domain("custom").threshold_declaration == (
        "capabilities[0] → CompanyMatching[2] → ConfidenceThreshold"
    )
    assert decode_capabilities(encode_capabilities(recipe)) == expanded
    with pytest.raises(
        ValueError, match=r"'custom'.*0.9.*CompanyMatching.*0.8.*capabilities\[1\]"
    ):
        compile_capabilities((*recipe, ConfidenceThreshold(0.8)), _CUSTOM)


def test_a_frozen_recipe_does_not_expand_application_code_again():
    class MutableRecipe(CompositeCapability):
        threshold = 0.9

        def expand(self) -> tuple[Capability, ...]:
            return ExactMatching(), ConfidenceThreshold(self.threshold)

    composite = MutableRecipe()
    captured = freeze_capabilities([composite])
    composite.threshold = 0.7
    assert compile_capabilities(captured, _CUSTOM).plans["custom"].threshold == 0.9


def test_composite_cycles_and_fresh_recursion_are_bounded():
    class Recursive(CompositeCapability):
        def expand(self):
            return (self,)

    class FreshRecursive(CompositeCapability):
        def expand(self):
            return (FreshRecursive(),)

    with pytest.raises(ValueError, match=r"Cycle in capability expansion.*Recursive"):
        freeze_capabilities([Recursive()])
    with pytest.raises(ValueError, match=r"expansion limit exceeded.*FreshRecursive"):
        freeze_capabilities([FreshRecursive()])


def test_composite_may_reappear_across_disjoint_scopes():
    recipe = CompanyMatching(0.9)
    domains = {**_CUSTOM, "org": DomainAvailability(fts="available")}
    selected = (ForDomain("custom", [recipe]), ForDomain("org", [recipe]))
    compiled = compile_capabilities(selected, domains)
    assert compiled.plans["custom"].threshold == compiled.plans["org"].threshold == 0.9
    assert decode_capabilities(encode_capabilities(selected)) == (
        ForDomain("custom", recipe.expand()),
        ForDomain("org", recipe.expand()),
    )


class RegistrationPrefix(CandidateSource):
    def __init__(
        self, *, name="registration-prefix", prefix="reg:", incomplete=False, fail=False
    ) -> None:
        self._name = name
        self.prefix = prefix
        self.incomplete = incomplete
        self.fail = fail
        self.closed = False

    @property
    def name(self) -> str:
        return self._name

    def supports(self, domain_pack_id: str) -> bool:
        return domain_pack_id == "custom"

    def close(self) -> None:
        self.closed = True

    def generate(self, ctx: GenerationContext) -> list[CandidateEvidence]:
        if self.fail:
            raise RuntimeError("controlled failure")
        if not ctx.text_norm.startswith(self.prefix):
            return []
        if self.incomplete:
            ctx.mark_incomplete()
        value = ctx.text_norm.removeprefix(self.prefix)
        ids = ctx.store.lookup_code("reg", value)
        return [
            CandidateEvidence(
                entity_id=entity_id,
                source_name=self.name,
                raw_score=1.0,
                rank=index,
                matched_field="code.reg",
                matched_value=value,
            )
            for index, entity_id in enumerate(ids[: ctx.budget], start=1)
        ]


def _prefix(factory=RegistrationPrefix, **overrides) -> SourceCapability:
    fields = {
        "id": "warehouse.registration_prefix",
        "version": "1",
        "domain": "custom",
        "requires_code_system": "reg",
        "provides": "exact_code",
        "factory": factory,
    }
    return SourceCapability(**(fields | overrides))


@contextmanager
def _resolver(records, capabilities, *, budget=50):
    with (
        Resolver.from_records(
            records,
            name="name",
            id="id",
            codes=["reg"],
            namespace="company",
            warm=False,
        ) as base,
        ExitStack() as cleanup,
    ):
        compiled = compile_capabilities(capabilities, _CUSTOM)
        pack = GenericPack(plan=compiled.plans["custom"], cleanup=cleanup)
        trace = MemoryTraceSink()
        runner = PipelineRunner(
            store=base._runner.store_for_domain("custom"),
            decision_policy=pack.decision_policy,
            scorer=pack.scorer,
            feature_extractor=pack.feature_extractor,
            constraints=pack.constraints,
            sources=pack.sources,
            pack_id="custom",
            budget=budget,
            trace_sink=trace,
        )
        with Resolver(runner=runner, warm=False) as resolver:
            yield resolver, trace


@pytest.mark.parametrize("selection", [(DefaultMatching(),), ()])
def test_registration_prefix_scores_as_exact_and_retains_source_identity(selection):
    records = [{"id": "a", "name": "Acme", "reg": "007"}]
    with _resolver(records, (*selection, _prefix())) as (resolver, trace):
        result = resolver.resolve("REG:007")
        assert result.status == ResolutionStatus.RESOLVED
        assert result.entity_id == "company/a"
        assert result.confidence == 0.95
        assert result.match_tier == MatchTier.EXACT_CODE
        assert result.reasons == (ReasonCode.EXACT_CODE_MATCH,)
        emitted = [
            event
            for event in trace.get_events()
            if event.source == "warehouse.registration_prefix"
        ]
        assert emitted
        assert emitted[0].data["source_version"] == "1"
        assert emitted[0].data["entity_ids"] == ["company/a"]


def test_extension_ties_are_preserved_with_builtin_and_beyond_budget():
    records = [
        {"id": "a", "name": "A Industries", "reg": "007"},
        {"id": "b", "name": "B Industries", "reg": "reg:007"},
    ]
    with _resolver(records, (DefaultMatching(), _prefix())) as (resolver, _):
        result = resolver.resolve("reg:007")
        assert result.status == ResolutionStatus.AMBIGUOUS
        assert {candidate.entity_id for candidate in result.candidates} == {
            "company/a",
            "company/b",
        }

    records = [{"id": str(i), "name": f"Company {i}", "reg": "007"} for i in range(10)]
    with _resolver(records, (_prefix(),), budget=1) as (resolver, _):
        result = resolver.resolve("reg:007")
        assert result.status == ResolutionStatus.AMBIGUOUS
        assert result.entity_id is None
        assert result.reasons == (ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE,)
        assert len(result.candidates) == 1


def test_source_can_report_its_own_incomplete_coverage():
    records = [{"id": "a", "name": "Acme", "reg": "007"}]
    extension = _prefix(lambda: RegistrationPrefix(incomplete=True))
    with _resolver(records, (extension,)) as (resolver, _):
        result = resolver.resolve("reg:007")
        assert result.status == ResolutionStatus.AMBIGUOUS
        assert result.reasons == (ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE,)


def test_source_cannot_return_an_id_outside_the_catalogue():
    class MissingEntity(RegistrationPrefix):
        def generate(self, ctx):
            return [
                *super().generate(ctx),
                CandidateEvidence(entity_id="company/absent", source_name=self.name),
            ]

    records = [{"id": "a", "name": "Acme", "reg": "007"}]
    with _resolver(records, (_prefix(MissingEntity),)) as (resolver, trace):
        result = resolver.resolve("reg:007")
        assert result.status == ResolutionStatus.ERROR
        assert result.entity_id is None
        assert any(
            event.source == "warehouse.registration_prefix"
            and event.data.get("error_type") == "ValueError"
            for event in trace.get_events()
        )


def test_source_errors_are_not_hidden_by_builtin_winner():
    records = [{"id": "a", "name": "Acme", "reg": "007"}]
    with _resolver(
        records, (DefaultMatching(), _prefix(lambda: RegistrationPrefix(fail=True)))
    ) as (resolver, trace):
        result = resolver.resolve("Acme")
        assert result.status == ResolutionStatus.ERROR
        assert any(
            event.source == "warehouse.registration_prefix"
            for event in trace.get_events()
        )


def test_scopes_and_requirements_validate_before_instantiation():
    def unexpected_factory():
        raise AssertionError("factory ran before open")

    decl = _prefix(unexpected_factory)
    with pytest.raises(ValueError, match=r"requires code system 'reg'.*is missing"):
        compile_capabilities(
            (decl,), {"custom": DomainAvailability(code_systems_complete=True)}
        )
    mixed = {**_CUSTOM, "geo": DomainAvailability()}
    with pytest.raises(ValueError, match=r"cannot target 'geo'.*ForDomain"):
        compile_capabilities((ExactMatching(), decl), mixed)
    selected = (ExactMatching(), ForDomain("custom", [decl]))
    compiled = compile_capabilities(selected, mixed)
    assert compiled.opaque_sources == (decl.id,)
    assert compiled.profile.for_domain("custom").sources[0].id == decl.id

    with pytest.raises(ValueError, match="collides with a built-in source"):
        compile_capabilities(
            (_prefix(unexpected_factory, id="custom_exact_code"),), _CUSTOM
        )
    with pytest.raises(ValueError, match="Duplicate source ID"):
        compile_capabilities((decl, decl), _CUSTOM)


def test_same_source_instance_cannot_be_reissued_and_failed_open_unwinds():
    singleton = RegistrationPrefix()
    declaration = _prefix(lambda: singleton)
    plan = compile_capabilities((declaration,), _CUSTOM).plans["custom"]
    with ExitStack() as cleanup:
        GenericPack(plan=plan, cleanup=cleanup)
        with pytest.raises(ValueError, match="fresh CandidateSource"):
            GenericPack(plan=plan, cleanup=cleanup)
        assert not singleton.closed
    assert singleton.closed
    with (
        pytest.raises(ValueError, match="fresh CandidateSource"),
        ExitStack() as cleanup,
    ):
        GenericPack(plan=plan, cleanup=cleanup)

    first = RegistrationPrefix()
    bad = RegistrationPrefix(name="custom_exact_code")
    declarations = (
        _prefix(lambda: first, id="a.source"),
        _prefix(lambda: bad, id="b.source"),
    )
    invalid = compile_capabilities(declarations, _CUSTOM).plans["custom"]
    with (
        pytest.raises(ValueError, match="colliding CandidateSource name"),
        ExitStack() as cleanup,
    ):
        GenericPack(plan=invalid, cleanup=cleanup)
    assert first.closed
    assert bad.closed


def test_wire_rebinds_exact_descriptor_without_running_factory():
    def unexpected_factory(_parameters):
        raise AssertionError("binding invoked application code")

    config = {"prefix": ["reg:"]}
    source = _prefix(
        unexpected_factory, implementation="warehouse-prefix-v1", parameters=config
    )
    config["prefix"].append("other:")
    script = decode_capabilities(encode_capabilities((source,)))
    assert source.parameters == {"prefix": ["reg:"]}
    assert bind_capabilities(script, [source]) == (source,)
    assert compile_capabilities((source,), _CUSTOM).opaque_sources == ()
    with pytest.raises(ValueError, match="Missing trusted binding"):
        bind_capabilities(script, [])
    with pytest.raises(ValueError, match="Duplicate trusted binding"):
        bind_capabilities(script, [source, source])
    with pytest.raises(ValueError, match="does not match"):
        bind_capabilities(
            script,
            [
                _prefix(
                    unexpected_factory,
                    implementation="warehouse-prefix-v1",
                    parameters=config,
                )
            ],
        )


def test_exact_name_source_uses_its_own_role():
    records = [{"id": "a", "name": "Acme", "reg": "007"}]
    source = _prefix(provides="exact_name")
    with _resolver(records, (source,)) as (resolver, _):
        result = resolver.resolve("reg:007")
        assert result.status == ResolutionStatus.RESOLVED
        assert result.confidence == 0.9
        assert result.match_tier == MatchTier.EXACT_NAME
        assert result.reasons == (ReasonCode.EXACT_NAME_MATCH,)


def test_incompatible_source_tier_rejected_at_open():
    class MismatchedTier(RegistrationPrefix):
        @property
        def tier(self) -> MatchTier:
            return MatchTier.FUZZY

    plan = compile_capabilities((_prefix(MismatchedTier),), _CUSTOM).plans["custom"]
    with (
        pytest.raises(ValueError, match=r"declares tier.*expected 'exact_code'"),
        ExitStack() as cleanup,
    ):
        GenericPack(plan=plan, cleanup=cleanup)


def test_incomplete_evidence_cannot_be_promoted_or_certify_ambiguity():
    from resolvekit.errors import AmbiguousResolutionError
    from resolvekit.evals import Ambiguous, Case, Dataset, IncompleteEvidenceError

    source = _prefix(
        lambda: RegistrationPrefix(incomplete=True),
        implementation="incomplete-registration-v1",
    )
    with Resolver.from_records(
        [{"id": "a", "name": "Acme", "reg": "007"}],
        id="id",
        name="name",
        namespace="company",
        codes=["reg"],
        capabilities=[source],
        warm=False,
        cache=False,
    ) as resolver:
        result = resolver.resolve("reg:007")
        assert len(result.candidates) == 1
        assert not result._candidate_preview_complete
        assert resolver.resolve_id("reg:007", on_ambiguous="null") is None
        with pytest.raises(
            AmbiguousResolutionError, match="Exact-match evidence is incomplete"
        ):
            resolver.resolve_id("reg:007", on_ambiguous="best")
        with pytest.raises(
            AmbiguousResolutionError, match="Exact-match evidence is incomplete"
        ):
            resolver.bulk(values=["reg:007"], on_ambiguous="best", to=None)
        report = Dataset(
            cases=[Case("reg:007", expected=Ambiguous(), id="incomplete")]
        ).evaluate(resolver)
    assert not report.rows[0].observed.candidates_complete
    assert report.rows[0].passed is None
    with pytest.raises(
        IncompleteEvidenceError, match=r"incomplete.*exact-match evidence is incomplete"
    ):
        report.assert_passed()


def test_nonempty_parameters_require_a_factory_that_accepts_them():
    source = _prefix(RegistrationPrefix, parameters={"prefix": "reg:"})
    plan = compile_capabilities((source,), _CUSTOM).plans["custom"]
    with (
        pytest.raises(ValueError, match="failed with its declared parameters mapping"),
        ExitStack() as cleanup,
    ):
        GenericPack(plan=plan, cleanup=cleanup)


def test_close_retires_source_and_store_after_inflight_generation():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    started = Event()
    proceed = Event()

    class Pending(RegistrationPrefix):
        def generate(self, ctx):
            started.set()
            assert proceed.wait(10)
            assert not self.closed
            return super().generate(ctx)

    source = Pending()
    with (
        ThreadPoolExecutor(max_workers=1) as pool,
        Resolver.from_records(
            [{"id": "a", "name": "Copper Finch", "reg": "007"}],
            name="name",
            id="id",
            codes=["reg"],
            capabilities=[_prefix(lambda: source)],
            cache=False,
            warm=False,
        ) as resolver,
    ):
        result = pool.submit(resolver.resolve_id, "REG:007")
        try:
            assert started.wait(10)
            resolver.close()
            assert not source.closed
        finally:
            proceed.set()
        assert result.result(timeout=10) == "custom/a"
        assert source.closed


@pytest.mark.parametrize(
    "operation", ["parse", "parse_bulk", "bulk", "view", "resolve"]
)
def test_close_drains_entire_operation(operation):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    if operation.startswith("parse"):
        pytest.importorskip("ahocorasick_rs")
    started, resume = Event(), Event()
    names = ["Aster Marine", "Copper Finch"]
    calls = []

    class Pending(RegistrationPrefix):
        def generate(self, ctx):
            calls.append(ctx.text_norm)
            if not started.is_set():
                started.set()
                assert resume.wait(10)
            return []

        def close(self):
            calls.append("closed")

    def query():
        if operation == "parse":
            return [hit.surface for hit in resolver.parse(" and ".join(names)).entities]
        if operation == "parse_bulk":
            return [hit.surface for hit in resolver.parse_bulk(values=names).entities]
        if operation == "view":
            return resolver.to("reg").bulk(values=names)
        if operation == "resolve":
            return resolver.resolve(names[0], to="reg")
        return resolver.bulk(values=names, to="reg")

    with (
        ThreadPoolExecutor(max_workers=1) as pool,
        Resolver.from_records(
            [{"name": name, "reg": str(i)} for i, name in enumerate(names)],
            name="name",
            codes=["reg"],
            capabilities=[DefaultMatching(), _prefix(Pending)],
            cache=False,
            warm=False,
        ) as resolver,
    ):
        path = resolver._selection.bases[0].load_path
        pending = pool.submit(query)
        try:
            assert started.wait(10)
            resolver.close()
            assert path.is_dir()
            with pytest.raises(RuntimeError, match="closed"):
                resolver.resolve(names[1])
        finally:
            resume.set()
        result = pending.result(timeout=10)
        if operation == "resolve":
            assert result == "0"
            assert calls == ["aster marine", "closed"]
        else:
            assert result == (names if operation.startswith("parse") else ["0", "1"])
            assert calls == ["aster marine", "copper finch", "closed"]
        assert not path.exists()


def test_source_can_request_close_and_release_before_store():
    calls = []

    class Closing(RegistrationPrefix):
        def generate(self, ctx):
            self.store = ctx.store
            resolver.close()
            try:
                resolver.resolve("next")
            except RuntimeError as exc:
                calls.append(str(exc))
            return super().generate(ctx)

        def close(self):
            calls.append(self.store.lookup_code("reg", "007"))
            resolver.close()

    with Resolver.from_records(
        [{"id": "a", "name": "Copper Finch", "reg": "007"}],
        name="name",
        id="id",
        codes=["reg"],
        capabilities=[_prefix(Closing)],
        cache=False,
        warm=False,
    ) as resolver:
        assert resolver.resolve("REG:007", to="reg") == "007"
    assert calls == ["Resolver has been closed", ["custom/a"]]


def test_deferred_cleanup_error_preserves_admitted_result(caplog):
    class Closing(RegistrationPrefix):
        def generate(self, ctx):
            resolver.close()
            return super().generate(ctx)

        def close(self):
            raise ValueError("source cleanup failed")

    with Resolver.from_records(
        [{"name": "Copper Finch", "reg": "007"}],
        name="name",
        codes=["reg"],
        capabilities=[_prefix(Closing)],
        cache=False,
        warm=False,
    ) as resolver:
        path = resolver._selection.bases[0].load_path
        assert resolver.resolve_id("REG:007") == "custom/0"
    assert "Deferred resolver cleanup failed" in caplog.text
    assert not path.exists()


def test_failed_exact_source_is_not_hidden_by_another_pack(geo_test_datapack):
    recipe = [
        DefaultMatching(),
        ForDomain("custom", [_prefix(lambda: RegistrationPrefix(fail=True))]),
    ]
    with (
        Resolver.from_records(
            [{"name": "Acme", "reg": "007"}],
            name="name",
            codes=["reg"],
            cache=False,
            warm=False,
        ) as records,
        Resolver.from_datapacks(
            datapack_paths=[geo_test_datapack, records._selection.bases[0].load_path],
            capabilities=recipe,
            routing_mode="hybrid",
            warm=False,
        ) as resolver,
    ):
        result = resolver.resolve("United States")
        assert result.is_ambiguous
        assert ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE in result.reasons
        assert result.candidates[0].entity_id == "country/USA"
        assert resolver.resolve("United States", domain="geo").is_resolved
