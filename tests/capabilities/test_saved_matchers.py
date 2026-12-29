"""Recipes, bundles and fingerprints of resolvers with custom matchers."""

import json
from dataclasses import replace

import pytest

from resolvekit import Resolver, ResolverSpec
from resolvekit.capabilities import (
    ConfidenceThreshold,
    DefaultMatching,
    ForDomain,
    Match,
    Matcher,
    PreferTypes,
    Question,
)
from resolvekit.errors import FingerprintError
from resolvekit.specs import RecordSource

ROWS = [{"key": "A17", "name": "Aster Marine"}, {"key": "B28", "name": "Beetle Tools"}]


def register(questions: list[Question]) -> list[list[Match]]:
    return [[Match(id="custom/A17")] if q.text == "KX-1" else [] for q in questions]


def similar(questions: list[Question]) -> list[list[Match]]:
    return [
        [Match(id="custom/B28", score=0.8)] if q.text == "zzqx" else []
        for q in questions
    ]


EXACT = Matcher("register", register, evidence="exact", batch_size=8, version="2")
INEXACT = Matcher("model", similar, evidence="inexact", accept_from=0.7, version="m/1")
SELECTION = (DefaultMatching(), EXACT, ForDomain("custom", [INEXACT]))
SAVED = [
    {"type": "default_matching"},
    {
        "type": "matcher",
        "name": "register",
        "evidence": "exact",
        "accept_from": None,
        "batch_size": 8,
        "version": "2",
    },
    {
        "type": "for_domain",
        "domain": "custom",
        "capabilities": [
            {
                "type": "matcher",
                "name": "model",
                "evidence": "inexact",
                "accept_from": 0.7,
                "batch_size": 256,
                "version": "m/1",
            }
        ],
    },
]


def companies(*capabilities) -> Resolver:
    return Resolver.from_records(
        ROWS,
        id="key",
        name="name",
        capabilities=capabilities,
        cache=False,
        warm=False,
    )


def check_opened(resolver: Resolver) -> None:
    assert resolver.capabilities == SELECTION
    assert resolver.resolve_id("KX-1") == "custom/A17"
    assert resolver.resolve_id("zzqx") == "custom/B28"


@pytest.fixture(scope="module", params=["recipe", "bundle"])
def reopen(request, tmp_path_factory):
    """Open the saved selection again with the given matchers."""
    if request.param == "recipe":
        spec = ResolverSpec(
            records=RecordSource("companies", id="key", name="name", cache=False),
            capabilities=SELECTION,
            warm=False,
        )
        text = spec.model_dump_json()
        saved = json.loads(text)["capabilities"]

        def open_again(matchers):
            restored = ResolverSpec.model_validate_json(text)
            assert restored == spec
            return Resolver.from_spec(
                restored, inputs={"companies": ROWS}, matchers=matchers
            )

    else:
        path = tmp_path_factory.mktemp("saved") / "bundle"
        with companies(*SELECTION) as resolver, resolver.snapshot() as snapshot:
            with snapshot.open() as opened:
                check_opened(opened)
            snapshot.export(path)
            identity = snapshot.id
        saved = json.loads((path / "manifest.json").read_bytes())["options"][
            "capabilities"
        ]

        def open_again(matchers):
            opened = Resolver.from_bundle(path, strict=True, matchers=matchers)
            assert opened.fingerprint() == identity
            return opened

    assert saved == SAVED
    return open_again


def test_round_trip(reopen):
    # The order of matchers= does not matter.
    with reopen([INEXACT, EXACT]) as resolver:
        check_opened(resolver)


@pytest.mark.parametrize(
    ("matchers", "message"),
    [
        ([EXACT], "model"),
        ([EXACT, INEXACT, replace(EXACT, name="other")], "other"),
        ([EXACT, INEXACT, INEXACT], "model"),
        ([replace(EXACT, evidence="inexact", accept_from=0.5), INEXACT], "evidence"),
        ([EXACT, replace(INEXACT, accept_from=0.8)], "model.*accept_from"),
        ([replace(EXACT, batch_size=9), INEXACT], "register.*batch_size"),
        ([replace(EXACT, version="3"), INEXACT], "register.*version"),
        ([EXACT, replace(INEXACT, version=None)], "model.*version"),
    ],
)
def test_supplied_matchers_must_equal_the_saved_ones(reopen, matchers, message):
    # The message must name the matcher and the field, so it is part of the contract.
    with pytest.raises(ValueError, match=message):
        reopen(matchers)


@pytest.mark.parametrize("matchers", [[EXACT, register], "register", EXACT])
def test_matchers_must_be_matcher_objects(reopen, matchers):
    with pytest.raises(TypeError):
        reopen(matchers)


def test_a_recipe_without_matchers_takes_none():
    with pytest.raises(ValueError, match="register"):
        Resolver.from_spec(ResolverSpec(source="auto"), matchers=[EXACT])


def test_fingerprint_covers_what_changes_an_answer():
    def identity(*capabilities):
        with companies(DefaultMatching(), *capabilities) as resolver:
            return resolver.fingerprint()

    expected = identity(INEXACT)
    assert identity(replace(INEXACT, batch_size=1)) == expected
    # One loaded domain, so the scope is the same.
    assert identity(ForDomain("custom", [INEXACT])) == expected
    others = [
        identity(),
        identity(replace(INEXACT, name="other")),
        identity(replace(INEXACT, accept_from=0.71)),
        identity(replace(INEXACT, version="m/2")),
        identity(replace(INEXACT, evidence="exact", accept_from=None)),
    ]
    assert len({expected, *others}) == 6


def test_fingerprint_covers_the_domain_of_a_matcher():
    identities = set()
    with Resolver.auto(domains=["geo", "org"], warm=False) as base:
        for matcher in (
            INEXACT,
            ForDomain("geo", [INEXACT]),
            ForDomain("org", [INEXACT]),
        ):
            with base.variant(capabilities=[DefaultMatching(), matcher]) as resolver:
                identities.add(resolver.fingerprint())
    assert len(identities) == 3


def test_a_matcher_without_a_version_has_no_fingerprint():
    # A recipe needs no fingerprint, so it can hold the matcher.
    unversioned = replace(EXACT, version=None)
    with companies(DefaultMatching(), unversioned, INEXACT) as resolver:
        for call in (resolver.fingerprint, resolver.snapshot):
            with pytest.raises(FingerprintError, match="register"):
                call()
    spec = ResolverSpec(source="auto", capabilities=[DefaultMatching(), unversioned])
    with Resolver.from_spec(spec, matchers=[unversioned]) as resolver:
        assert resolver.capabilities == (DefaultMatching(), unversioned)


def test_selections_without_matchers_are_saved_as_before(tmp_path):
    selection = [
        DefaultMatching(),
        ConfidenceThreshold(0.6),
        ForDomain("custom", [PreferTypes(["a"])]),
    ]
    assert ResolverSpec(source="auto", capabilities=selection).model_dump_json() == (
        '{"version":1,"source":"auto","module_ids":null,"datapack_paths":null,'
        '"domains":null,"routing_mode":"auto","trace":false,"max_query_length":1000,'
        '"cache_size":1024,"default_timeout":null,"capabilities":['
        '{"type":"default_matching"},{"type":"confidence_threshold","value":0.6},'
        '{"type":"for_domain","domain":"custom","capabilities":['
        '{"type":"prefer_types","types":["a"]}]}],"default_to":null,'
        '"on_missing":"auto","warm":true}'
    )
    with (
        Resolver.from_records(
            ROWS,
            id="key",
            name="name",
            capabilities=selection,
            sentinel_blocklist=None,
            cache=False,
            warm=False,
        ) as resolver,
        resolver.snapshot() as snapshot,
    ):
        manifest = snapshot.export(tmp_path / "bundle") / "manifest.json"
    # The digest covers every byte of the saved options.
    assert json.loads(manifest.read_bytes())["options_digest"] == (
        "43a0a6b5cc9b0106fe5bb0829bdd3a4e537a08d136e2757b9a3059cba480ee6b"
    )
