"""Recipes, bundles and fingerprints of resolvers with capabilities of your own."""

import json
from dataclasses import dataclass, field, replace

import pytest

from resolvekit import Resolver, ResolverSpec
from resolvekit.capabilities import (
    Candidate,
    Capability,
    DefaultMatching,
    ForDomain,
    Match,
    PreferTypes,
)
from resolvekit.errors import CapabilityBindingError, FingerprintError
from resolvekit.specs import Modules, RecordSource

ROWS = [{"key": "A17", "name": "Aster Marine"}, {"key": "B28", "name": "Beetle Tools"}]


class Register(Capability):
    version = "2"
    batch_size = 8
    hint_keys = frozenset({"year", "country"})
    overrides_stored = True

    def match(self, question):
        return Match(id="custom/A17") if question.text == "KX-1" else None


@dataclass(frozen=True)
class Model(Capability):
    """An object can set its own name and version."""

    name: str
    threshold: float = 0.7
    words: tuple[str, ...] = field(default=("zzqx",), kw_only=True)
    version: str | None = "m/1"

    def search(self, question):
        if question.text not in self.words:
            return None
        return [Candidate(id="custom/B28", score=0.8, accept=self.threshold <= 0.8)]


REGISTER = Register()
MODEL = Model("model")
SELECTION = (DefaultMatching(), REGISTER, ForDomain("custom", [MODEL]))
SAVED = [
    {"type": "default_matching"},
    {
        "type": "custom",
        "name": "Register",
        "version": "2",
        "batch_size": 8,
        "hint_keys": ["country", "year"],
        "overrides_stored": True,
        "settings": {},
    },
    {
        "type": "for_domain",
        "domain": "custom",
        "capabilities": [
            {
                "type": "custom",
                "name": "Model",
                "version": "m/1",
                "batch_size": 256,
                "hint_keys": [],
                "overrides_stored": False,
                "settings": {
                    "name": "model",
                    "threshold": 0.7,
                    "words": ["zzqx"],
                    "version": "m/1",
                },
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
    [default, register, scope] = resolver.capabilities
    assert (default, scope) == (DefaultMatching(), SELECTION[2])
    assert type(register) is Register
    assert resolver.resolve_id("KX-1") == "custom/A17"
    assert resolver.resolve_id("zzqx") == "custom/B28"


@pytest.fixture(scope="module", params=["recipe", "bundle"])
def reopen(request, tmp_path_factory):
    """Open the saved selection again with the given classes."""
    if request.param == "recipe":
        spec = ResolverSpec(
            sources=[RecordSource("companies", id="key", name="name", cache=False)],
            capabilities=SELECTION,
            warm=False,
        )
        text = spec.model_dump_json()
        saved = json.loads(text)["capabilities"]

        def open_again(classes):
            restored = ResolverSpec.model_validate_json(text)
            assert restored.model_dump_json() == text
            return Resolver.from_spec(
                restored, inputs={"companies": ROWS}, capability_types=classes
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

        def open_again(classes):
            opened = Resolver.from_bundle(path, strict=True, capability_types=classes)
            assert opened.fingerprint() == identity
            return opened

    assert saved == SAVED
    return open_again


def test_round_trip(reopen):
    # The order does not matter, and nor does a class that the file does not use.
    with reopen([Model, type("Unused", (Register,), {}), Register]) as resolver:
        check_opened(resolver)


def changed(kind, **attributes):
    return type(kind.__name__, (kind,), attributes)


@dataclass(frozen=True)
class NarrowModel(Capability):
    name: str

    def search(self, question):
        return None


@pytest.mark.parametrize(
    ("classes", "message"),
    [
        ([Register], "Model"),
        ([Register, Model, changed(Model)], "Model"),
        ([changed(Register, version="3"), Model], "Register.*version"),
        ([changed(Register, batch_size=9), Model], "Register.*batch_size"),
        ([changed(Register, hint_keys=frozenset()), Model], "Register.*hint_keys"),
        (
            [changed(Register, overrides_stored=False), Model],
            "Register.*overrides_stored",
        ),
        ([Register, type("Model", (NarrowModel,), {})], "Model.*settings"),
    ],
)
def test_supplied_classes_must_fit_the_saved_ones(reopen, classes, message):
    # The message must name the class and the difference: it is part of the contract.
    with pytest.raises(CapabilityBindingError, match=message):
        reopen(classes)


@pytest.mark.parametrize("classes", [[Register, MODEL], "Register", Register, [int]])
def test_capability_types_must_be_capability_classes(reopen, classes):
    with pytest.raises(TypeError):
        reopen(classes)


def test_a_live_object_cannot_be_saved():
    @dataclass(frozen=True)
    class Live(Capability):
        version = "1"
        client: object

        def match(self, question):
            return None

    live = Live(object())
    with companies(DefaultMatching(), live) as resolver:
        # It can be used, but not identified or saved.
        assert resolver.resolve_id("Aster Marine") == "custom/A17"
        with pytest.raises(FingerprintError, match="Live"):
            resolver.fingerprint()
    with pytest.raises(ValueError, match="Live"):
        ResolverSpec(sources=[Modules()], capabilities=[live])


def test_fingerprint_covers_what_changes_an_answer():
    def identity(*capabilities):
        with companies(DefaultMatching(), *capabilities) as resolver:
            return resolver.fingerprint()

    expected = identity(MODEL)
    assert identity(replace(MODEL)) == expected
    assert identity(changed(Model, batch_size=1)("model")) == expected
    # One loaded domain, so the scope is the same.
    assert identity(ForDomain("custom", [MODEL])) == expected
    others = [
        identity(),
        identity(replace(MODEL, name="other")),
        identity(replace(MODEL, threshold=0.71)),
        identity(replace(MODEL, version="m/2")),
        identity(changed(Model, overrides_stored=True)("model")),
        identity(changed(Model, hint_keys=frozenset({"year"}))("model")),
    ]
    assert len({expected, *others}) == 7


def test_fingerprint_covers_the_domain_of_a_capability():
    identities = set()
    with Resolver.auto(domains=["geo", "org"], warm=False) as base:
        for declared in (MODEL, ForDomain("geo", [MODEL]), ForDomain("org", [MODEL])):
            with base.variant(capabilities=[DefaultMatching(), declared]) as resolver:
                identities.add(resolver.fingerprint())
    assert len(identities) == 3


def test_a_capability_without_a_version_has_no_fingerprint():
    # A recipe needs no fingerprint, so it can hold the capability.
    unversioned = replace(MODEL, version=None)
    with companies(DefaultMatching(), unversioned, REGISTER) as resolver:
        for call in (resolver.fingerprint, resolver.snapshot):
            with pytest.raises(FingerprintError, match="model"):
                call()
    spec = ResolverSpec(
        sources=[Modules()], capabilities=[DefaultMatching(), unversioned]
    )
    with Resolver.from_spec(spec, capability_types=[Model]) as resolver:
        assert resolver.capabilities == (DefaultMatching(), unversioned)


def test_selections_of_built_in_capabilities_are_saved_as_before(tmp_path):
    selection = [
        DefaultMatching(),
        ForDomain("custom", [PreferTypes(["a"])]),
    ]
    assert ResolverSpec(
        sources=[Modules()], capabilities=selection
    ).model_dump_json() == (
        '{"version":1,"sources":[{"type":"modules","ids":null}],'
        '"trace":false,"max_query_length":1000,'
        '"cache_size":1024,"default_timeout":null,"capabilities":['
        '{"type":"default_matching"},'
        '{"type":"for_domain","domain":"custom","capabilities":['
        '{"type":"prefer_types","types":["a"]}]}],"warm":true}'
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
        "51929cfc274a8ad94e591ee963cdf0a56b1d030eb33381dacb0b472b7a7c6a92"
    )
