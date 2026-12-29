"""Public composition journeys on a private BYOD catalogue."""

import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from threading import Event

import pytest

import resolvekit as rk
from resolvekit import AmbiguousResolutionError, Resolver, SentinelBlocklist
from resolvekit.capabilities import (
    DefaultMatching,
    ExactMatching,
    ForDomain,
    FullTextSearch,
    FuzzyMatching,
    PreferTypes,
    ResolverSettings,
)
from resolvekit.core.model import ReasonCode
from resolvekit.core.util.normalization import NormalizationProfile, TextNormalizer
from resolvekit.packs.custom.sources import CustomExactCodeSource
from resolvekit.specs import Column

ROWS = [
    {"key": "A17", "name": "Aster Marine", "alias": "Aster Boats", "reg": "777"},
    {"key": "B28", "name": "Aster Tools", "alias": "Beetle", "reg": "778"},
]


class ShoutNormalizer(TextNormalizer):
    pass


class AllowAll(SentinelBlocklist):
    def is_blocked(self, text):
        return False


def catalogue(**kwargs):
    return Resolver.from_records(
        ROWS,
        id="key",
        name="name",
        aliases="alias",
        codes=["reg"],
        namespace="company",
        cache=False,
        warm=False,
        **kwargs,
    )


def test_direct_construction_and_independent_variant():
    matching = [ExactMatching(), FullTextSearch()]
    resolver = catalogue(capabilities=matching)
    matching.clear()
    assert resolver.capabilities == (ExactMatching(), FullTextSearch())
    profile = resolver.profile.for_domain("custom")
    assert profile.code_systems == {"reg"}
    assert profile.full_text_search.enabled
    assert not profile.fuzzy_retrieval.enabled
    assert resolver.resolve_id("Astar Marine") is None
    candidate = resolver.variant(capabilities=[*resolver.capabilities, FuzzyMatching()])
    resolver.close()
    try:
        assert candidate.resolve_id("Astar Marine") == "company/A17"
    finally:
        candidate.close()
    assert not resolver._selection.bases[0].load_path.exists()
    with pytest.raises(RuntimeError, match="closed"):
        resolver.variant(capabilities=[ExactMatching()])


def test_profile_shows_open_settings():
    with catalogue() as resolver:
        settings = resolver.profile.settings
        assert settings.default_timeout is None
        assert settings.normalizer == NormalizationProfile()
        assert settings.default_blocklist
        assert settings.blocklist_size > 0
        size = settings.blocklist_size
    with (
        catalogue(
            max_query_length=50,
            default_timeout=5,
            normalizer=ShoutNormalizer(),
            sentinel_blocklist=SentinelBlocklist(extra={"nothing"}),
        ) as resolver,
        resolver.variant(capabilities=resolver.capabilities) as peer,
    ):
        for opened in (resolver, peer):
            assert opened.profile.settings == ResolverSettings(
                max_query_length=50,
                default_timeout=5.0,
                normalizer="ShoutNormalizer",
                blocklist_size=size + 1,
                default_blocklist=False,
            )
    for blocklist, expected in ((None, 0), (AllowAll(), None)):
        with catalogue(sentinel_blocklist=blocklist) as resolver:
            settings = resolver.profile.settings
            assert settings.blocklist_size == expected
            assert not settings.default_blocklist


def test_all_family_selections():
    with catalogue() as baseline:
        for exact, full_text, fuzzy in list(product([False, True], repeat=3))[1:]:
            matching = [
                family()
                for enabled, family in (
                    (exact, ExactMatching),
                    (full_text, FullTextSearch),
                    (fuzzy, FuzzyMatching),
                )
                if enabled
            ]
            with baseline.variant(capabilities=matching) as candidate:
                assert candidate.resolve_id("777") == ("company/A17" if exact else None)
                assert candidate.resolve_id("Astar Marine") == (
                    "company/A17" if fuzzy else None
                )
                assert candidate.resolve_id("Tester Tools") == (
                    "company/B28" if fuzzy else None
                )
        assert baseline.resolve_id("Astar Marine") == "company/A17"


def test_reopen_preserves_matching_and_aliases():
    with (
        catalogue(capabilities=[ExactMatching()]) as resolver,
        resolver.augment(
            [{"reg": "777", "alias": "Trawler"}],
            link_on=["reg"],
            add_aliases="alias",
            cache=False,
        ) as child,
    ):
        assert child.capabilities == resolver.capabilities
        assert child.resolve_id("Trawler") == "company/A17"
        assert child.resolve_id("Astar Marine") is None


@pytest.mark.parametrize(
    "selection",
    [
        [],
        [DefaultMatching(), ExactMatching()],
    ],
)
def test_bad_plan_fails_without_losing_baseline(selection):
    with catalogue() as resolver:
        with pytest.raises(ValueError):
            resolver.variant(capabilities=selection)
        assert resolver.resolve_id("Aster Boats") == "company/A17"


@pytest.mark.parametrize(
    "constructor",
    [
        Resolver.auto,
        Resolver.lite,
        Resolver.from_modules,
        Resolver.from_datapacks,
        Resolver.from_records,
    ],
)
def test_removed_argument_names_its_replacement(constructor):
    with pytest.raises(TypeError, match="min_tier="):
        constructor(confidence_threshold=None)
    # Resolver() takes a runner and no capabilities.
    with pytest.raises(TypeError, match="score_threshold="):
        Resolver(confidence_threshold=None)
    for opened in (constructor, Resolver):
        with pytest.raises(TypeError, match="domain="):
            opened(routing_mode="auto")


def test_confidence_names_its_replacement():
    with catalogue() as resolver:
        with pytest.raises(TypeError, match="min_score="):
            resolver.parse("Aster Boats", confidence_threshold=0.5)
        with pytest.raises(TypeError, match="min_score="):
            resolver.parse_bulk(values=["Aster Boats"], confidence_threshold=0.5)
        result = resolver.resolve("Aster Boats")
        (mention,) = resolver.parse("Aster Boats").entities
        for scored in (result, result.candidates[0], mention):
            assert scored.score is not None
            with pytest.raises(AttributeError, match="is now score"):
                _ = scored.confidence


def test_capabilities_cannot_be_none():
    with pytest.raises(TypeError, match="capabilities"):
        catalogue(capabilities=None)


TWINS = [
    {"key": "A", "name": "Twin", "kind": "company"},
    {"key": "B", "name": "Twin", "kind": "fund"},
    {"key": "C", "name": "Single", "kind": "company"},
]


def twins(**kwargs):
    return Resolver.from_records(
        TWINS,
        id="key",
        name="name",
        entity_type=Column("kind"),
        namespace="twin",
        cache=False,
        warm=False,
        **kwargs,
    )


def test_resolver_preference_yields_to_the_call():
    with (
        twins(attrs=["key"]) as base,
        base.variant(
            capabilities=[*base.capabilities, PreferTypes("fund")]
        ) as resolver,
        rk.override(resolver),
    ):
        assert base.resolve_id("Twin", on_ambiguous="null") is None
        assert resolver.profile.for_domain("custom").preferred_types == ("fund",)
        assert resolver.fingerprint() != base.fingerprint()
        assert resolver.require_id("Twin") == "twin/B"

        view = resolver.to("key")
        assert view.resolve("Twin") == "B"
        assert view.resolve("Twin", prefer_types="company") == "A"
        with pytest.raises(AmbiguousResolutionError):
            view.resolve("Twin", prefer_types=None)
        calls = {
            "resolve": lambda **rule: resolver.resolve("Twin", **rule).entity_id,
            "resolve_id": lambda **rule: resolver.resolve_id(
                "Twin", on_ambiguous="null", **rule
            ),
            "bulk": lambda **rule: resolver.bulk(values=["Twin"], **rule)[0].entity_id,
            "view id": lambda **rule: view.resolve_id(
                "Twin", on_ambiguous="null", **rule
            ),
            "view bulk": lambda **rule: {"A": "twin/A", "B": "twin/B"}.get(
                view.bulk(values=["Twin"], on_ambiguous="null", **rule)[0]
            ),
            "module resolve": lambda **rule: rk.resolve("Twin", **rule).entity_id,
            "module resolve_id": lambda **rule: rk.resolve_id(
                "Twin", on_ambiguous="null", **rule
            ),
            "module bulk": lambda **rule: rk.bulk(values=["Twin"], **rule)[0].entity_id,
        }
        for name, call in calls.items():
            assert call() == "twin/B", name
            assert call(prefer_types="company") == "twin/A", name
            assert call(prefer_types=None) is None, name

        text = "Paid by Twin today"
        for [mention] in (resolver.parse(text), resolver.parse_bulk(values=[text])):
            assert (mention.entity_id, mention.entity_type) == ("twin/B", "fund")

        # It breaks ties between exact matches and changes nothing else.
        for query in ("Single", "Twinn", "nothing alike"):
            assert resolver.resolve(query).to_dict() == base.resolve(query).to_dict()


def test_override_receives_an_explicit_none():
    class Loud(Resolver):
        rules = ()

        def resolve(self, text, **kwargs):
            self.rules = (*self.rules, kwargs.get("prefer_types", "omitted"))
            return super().resolve(text, **kwargs)

    resolver = Loud.from_records(
        TWINS,
        id="key",
        name="name",
        entity_type=Column("kind"),
        capabilities=[PreferTypes("fund")],
        cache=False,
        warm=False,
    )
    with resolver:
        assert resolver.resolve_id("Twin") == "custom/B"
        assert (
            resolver.resolve_id("Twin", prefer_types=None, on_ambiguous="null") is None
        )
        assert resolver.rules == ("omitted", None)


def test_scoped_preference_concerns_candidates_of_its_domain(monkeypatch, tmp_path):
    from resolvekit.core import registry
    from resolvekit.packs.custom import GenericPack

    registry._ensure_builtin_factories()
    monkeypatch.setitem(registry._pack_factories, "products", GenericPack)
    with twins() as records:
        source = records._selection.bases[0].load_path
        packs = [shutil.copytree(source, tmp_path / name) for name in ("a", "b")]
    metadata = json.loads((packs[1] / "metadata.json").read_text())
    metadata |= {"domain_pack_id": "products", "module_id": "products.twins"}
    (packs[1] / "metadata.json").write_text(json.dumps(metadata))

    fund = PreferTypes("fund")
    company = PreferTypes("company")
    with Resolver.from_datapacks(datapack_paths=packs, warm=False) as base:
        for selection, expected in (
            ([], None),
            ([fund], None),  # One fund in each domain.
            ([ForDomain("products", [fund])], ("products", "twin/B")),
            ([ForDomain("custom", [company])], ("custom", "twin/A")),
            ([ForDomain("products", [fund]), company], None),
        ):
            with base.variant(capabilities=[DefaultMatching(), *selection]) as resolver:
                result = resolver.resolve("Twin")
                found = (result.pack_id, result.entity_id)
                assert (found if result.is_resolved else None) == expected
                # The preference of a call covers every domain.
                assert resolver.resolve("Twin", prefer_types="fund").is_ambiguous


def test_exact_only_skips_custom_name_counts(monkeypatch):
    from resolvekit.core.store.sqlite import SQLiteEntityStore

    def unexpected(*args):
        pytest.fail("disabled retrieval counted names")

    monkeypatch.setattr(SQLiteEntityStore, "bounded_suggest_name_count", unexpected)
    monkeypatch.setattr(SQLiteEntityStore, "iter_suggest_names", unexpected)
    with catalogue(capabilities=[ExactMatching()]) as resolver:
        profile = resolver.profile.for_domain("custom")
        assert not profile.fuzzy_retrieval.enabled
        assert resolver.resolve_id("Aster Marine") == "company/A17"
        with resolver.augment(
            [{"reg": "777", "alias": "Trawler"}],
            link_on=["reg"],
            add_aliases="alias",
            cache=False,
        ) as child:
            assert child.resolve_id("Trawler") == "company/A17"


@pytest.mark.parametrize("count", [0, 25_001])
def test_unavailable_generation_keeps_reranking(monkeypatch, count):
    from resolvekit.core.store.sqlite import SQLiteEntityStore

    def unexpected(*args, **kwargs):
        pytest.fail("unavailable retrieval read the full name stream")

    monkeypatch.setattr(
        SQLiteEntityStore, "bounded_suggest_name_count", lambda self, limit: count
    )
    monkeypatch.setattr(SQLiteEntityStore, "iter_suggest_names", unexpected)
    with catalogue() as resolver:
        profile = resolver.profile.for_domain("custom")
        assert not profile.fuzzy_retrieval.enabled
        assert profile.fuzzy_reranking.enabled
        assert resolver.resolve_id("noplausibleresult") is None
        assert resolver.resolve_id("Astar Marine") is None
        assert resolver.resolve_id("Marine") == "company/A17"


def test_auto_suggestions_stop_early_and_forced_suggestions_still_run(monkeypatch):
    from resolvekit.core.engine import suggest_rank
    from resolvekit.core.store.sqlite import SQLiteEntityStore

    read = SQLiteEntityStore.iter_suggest_names
    streams = []

    def counted(self, **kwargs):
        n = 0
        try:
            for row in read(self, **kwargs):
                n += 1
                yield row
        finally:
            streams.append(n)

    monkeypatch.setattr(suggest_rank, "FUZZY_AUTO_MAX_NAMES", 1)
    monkeypatch.setattr(SQLiteEntityStore, "iter_suggest_names", counted)
    with catalogue(capabilities=[ExactMatching()]) as resolver:
        entity_type = resolver.entity("company/A17").entity_type
        # Only an explicit "always" may request an uncapped scan.
        assert not resolver.suggest("Astar Marine", fuzzy="typo")
        for scope in (None, entity_type):
            for _ in range(2):
                assert not resolver.suggest(
                    "Astar Marine", fuzzy="auto", entity_type=scope
                )
            assert (
                resolver.suggest("Astar Marine", fuzzy="always", entity_type=scope)[
                    0
                ].entity_id
                == "company/A17"
            )
            assert not resolver.suggest("Astar Marine", fuzzy="auto", entity_type=scope)
        assert streams == [2, 4, 2, 4]


@pytest.mark.parametrize(
    ("domain", "subclassed"), [("products", False), ("products", True), ("org", False)]
)
def test_registered_pack_on_another_domain(monkeypatch, tmp_path, domain, subclassed):
    from resolvekit.core import registry
    from resolvekit.packs.custom import GenericPack
    from resolvekit.packs.geo import GeoPack

    class ProductPack(GenericPack):
        """A subclass owns its matching, so only the default can be declared."""

        def __init__(self):
            super().__init__()

    registry._ensure_builtin_factories()
    monkeypatch.setitem(
        registry._pack_factories, domain, ProductPack if subclassed else GenericPack
    )
    matching = [DefaultMatching() if subclassed else ExactMatching()]
    with catalogue() as records:
        pack = shutil.copytree(records._selection.bases[0].load_path, tmp_path / "pack")
    metadata = json.loads((pack / "metadata.json").read_text())
    metadata["domain_pack_id"] = domain
    (pack / "metadata.json").write_text(json.dumps(metadata))
    with Resolver.from_datapacks(datapack_paths=[pack], warm=False) as resolver:
        assert resolver.resolve_id("Astar Marine") == "company/A17"
        candidate = resolver.variant(capabilities=matching)
    with candidate:
        assert candidate.resolve_id("Aster Marine") == "company/A17"
        with candidate.variant(capabilities=candidate.capabilities) as again:
            assert again.capabilities == candidate.capabilities
        if not subclassed:
            with candidate.variant(capabilities=[FuzzyMatching()]) as fuzzy:
                assert fuzzy.resolve_id("Astar Marine") == "company/A17"

    # The pack of another domain owns its matching too.
    monkeypatch.setitem(registry._pack_factories, domain, GeoPack)
    with pytest.raises(ValueError, match=r"supports only DefaultMatching"):
        Resolver.from_datapacks(
            datapack_paths=[pack], capabilities=[ExactMatching()], warm=False
        )


def test_truncated_exact_evidence_cannot_be_promoted_or_certify_ambiguity():
    from resolvekit.errors import AmbiguousResolutionError
    from resolvekit.evals import Ambiguous, Case, Dataset, IncompleteEvidenceError

    # More owners than the resolver retrieves for one query.
    rows = [{"name": f"Company {i}", "reg": "007"} for i in range(30)]
    with Resolver.from_records(
        rows,
        name="name",
        codes=["reg"],
        capabilities=[ExactMatching()],
        cache=False,
        warm=False,
    ) as resolver:
        result = resolver.resolve("007")
        assert result.reasons == (ReasonCode.AMBIGUOUS_INCOMPLETE_EVIDENCE,)
        assert not result._candidate_preview_complete
        assert resolver.resolve_id("007", on_ambiguous="null") is None
        with pytest.raises(AmbiguousResolutionError):
            resolver.resolve_id("007", on_ambiguous="best")
        with pytest.raises(AmbiguousResolutionError):
            resolver.bulk(values=["007"], on_ambiguous="best", to=None)
        report = Dataset(
            cases=[Case("007", expected=Ambiguous(), id="incomplete")]
        ).evaluate(resolver)
    assert not report.rows[0].observed.candidates_complete
    assert report.rows[0].passed is None
    with pytest.raises(IncompleteEvidenceError):
        report.assert_passed()


@pytest.mark.parametrize(
    "operation", ["parse", "parse_bulk", "bulk", "view", "resolve"]
)
def test_close_drains_entire_operation(monkeypatch, operation):
    started, resume = Event(), Event()
    names = ["Aster Marine", "Aster Tools"]
    calls = []
    generate = CustomExactCodeSource.generate

    def pending_generate(self, ctx):
        calls.append(ctx.text_norm)
        if not started.is_set():
            started.set()
            assert resume.wait(10)
        return generate(self, ctx)

    monkeypatch.setattr(CustomExactCodeSource, "generate", pending_generate)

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

    with ThreadPoolExecutor(max_workers=1) as pool, catalogue() as resolver:
        close_runner = resolver._runner.close

        def record_close():
            calls.append("closed")
            close_runner()

        monkeypatch.setattr(resolver._runner, "close", record_close)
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
            assert result == "777"
            assert calls == ["aster marine", "closed"]
        else:
            expected = names if operation.startswith("parse") else ["777", "778"]
            assert result == expected
            assert calls == ["aster marine", "aster tools", "closed"]
        assert not path.exists()


def test_close_during_a_query_keeps_its_result_when_cleanup_fails(monkeypatch, caplog):
    generate = CustomExactCodeSource.generate
    rejected = []

    def closing_generate(self, ctx):
        resolver.close()
        try:
            resolver.resolve("next")
        except RuntimeError as exc:
            rejected.append(exc)
        return generate(self, ctx)

    monkeypatch.setattr(CustomExactCodeSource, "generate", closing_generate)
    with catalogue() as resolver:
        path = resolver._selection.bases[0].load_path
        close_runner = resolver._runner.close

        def failing_close():
            close_runner()
            raise ValueError("cleanup failed")

        monkeypatch.setattr(resolver._runner, "close", failing_close)
        assert resolver.resolve_id("777") == "company/A17"
    assert len(rejected) == 1
    assert "Deferred resolver cleanup failed" in caplog.text
    assert not path.exists()
