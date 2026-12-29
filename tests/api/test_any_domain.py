"""A domain without a pack of its own uses the generic rules under its own name."""

import json
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

import resolvekit as rk
from resolvekit import ResolutionStatus, Resolver, ResolverSpec
from resolvekit.capabilities import (
    ConfidenceThreshold,
    DefaultMatching,
    ExactMatching,
    ForDomain,
)
from resolvekit.specs import Overlay, RecordSource

ROWS = [
    {"code": "NVC", "title": "Novarian crown", "sign": "Nk"},
    {"code": "ZLD", "title": "Zeldish dollar", "sign": "Zd"},
]


def open_records(**options) -> Resolver:
    return Resolver.from_records(
        ROWS, name="title", id="code", codes=["sign"], domain="currency", **options
    )


def open_recipe() -> Resolver:
    source = RecordSource(
        "rows", name="title", id="code", codes=["sign"], domain="currency"
    )
    return Resolver.from_spec(ResolverSpec(records=source), inputs={"rows": ROWS})


def open_with_overlay() -> Resolver:
    spec = ResolverSpec(
        records=RecordSource("rows", name="title", id="code", domain="currency"),
        overlays=[Overlay("signs", link_on=["name"], add_codes=["sign"])],
    )
    signs = [{"name": row["title"], "sign": row["sign"]} for row in ROWS]
    return Resolver.from_spec(spec, inputs={"rows": ROWS, "signs": signs})


@pytest.fixture(autouse=True)
def cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path / "cache"))


@pytest.fixture(params=[open_records, open_recipe, open_with_overlay])
def resolver(request: pytest.FixtureRequest) -> Iterator[Resolver]:
    opener: Callable[[], Resolver] = request.param
    with opener() as resolver:
        yield resolver


def check_answers(resolver: Resolver) -> None:
    assert resolver.domains == ["currency"]
    assert resolver.available_entity_types() == {"currency"}
    assert resolver.code_systems() == {"sign"}

    for text in ("Novarian crown", "NOVARIAN CROWN", "Novarian crwn", "Nk"):
        result = resolver.resolve(text, domain="currency")
        assert (result.pack_id, result.entity_id) == ("currency", "currency/NVC")
    assert resolver.resolve("Harbour bridge").status is ResolutionStatus.NO_MATCH
    typed = resolver.resolve("Novarian crown", context={"entity_types": ["currency"]})
    assert typed.entity_id == "currency/NVC"

    rows = resolver.bulk(values=["Zeldish dollar", "Harbour bridge"], domain="currency")
    assert [(row.pack_id, row.entity_id) for row in rows] == [
        ("currency", "currency/ZLD"),
        ("currency", None),
    ]

    parsed = resolver.parse("Paid in Novarian crown today.", domain="currency")
    assert [(e.pack_id, e.entity_id) for e in parsed.entities] == [
        ("currency", "currency/NVC")
    ]
    suggestions = resolver.suggest("Zeld", domain="currency", entity_type="currency")
    assert [s.entity_id for s in suggestions] == ["currency/ZLD"]
    snapped = resolver.snap(
        query="Zeldish dolar", candidates=["Novarian crown", "Zeldish dollar"]
    )
    assert snapped == "currency/ZLD"

    entity = resolver.entity("currency/ZLD", domain="currency")
    assert entity is not None
    assert entity.entity_type == "currency"
    assert resolver.entity(sign="Zd") == entity


def test_every_verb_works_under_the_given_name(resolver: Resolver) -> None:
    check_answers(resolver)


def test_augment_adds_to_the_domain(resolver: Resolver) -> None:
    rows = [
        {"name": "Novarian crown", "nick": "Novak"},
        {"name": "Ostrian mark", "nick": "Ostmark"},
    ]
    with resolver.augment(
        rows, link_on=["name"], add_aliases="nick", on_miss="mint"
    ) as child:
        assert child.resolve_id("Novak") == "currency/NVC"
        minted = child.resolve("Ostmark", include_entity=True)
        assert minted.pack_id == "currency"
        assert minted.entity is not None
        assert minted.entity.entity_type == "currency"
        with child.snapshot() as snapshot, snapshot.open() as reopened:
            assert reopened.resolve_id("Novak") == "currency/NVC"


def test_capabilities_can_name_the_domain() -> None:
    selection = [
        DefaultMatching(),
        ForDomain("currency", [ExactMatching(), ConfidenceThreshold(0.8)]),
    ]
    with open_records(capabilities=selection) as resolver:
        profile = resolver.profile.for_domain("currency")
        assert profile.confidence_threshold == 0.8
        assert not profile.fuzzy_retrieval.enabled
        assert resolver.resolve_id("Novarian crown") == "currency/NVC"
        assert resolver.resolve("Novarian crwn").status is ResolutionStatus.NO_MATCH


def test_snapshot_and_bundle_reopen_the_domain(
    resolver: Resolver, tmp_path: Path
) -> None:
    fingerprint = resolver.fingerprint()
    with resolver.snapshot() as snapshot:
        with snapshot.open() as reopened:
            assert reopened.fingerprint() == fingerprint
        snapshot.export(tmp_path / "bundle")
    with Resolver.from_bundle(tmp_path / "bundle", strict=True) as deployed:
        assert deployed.fingerprint() == fingerprint
        check_answers(deployed)


def test_the_domain_works_beside_geo() -> None:
    geo = Path(rk.__file__).parent / "_data" / "geo" / "countries"
    with open_records(cache=False) as built:
        path = built._selection.bases[0].load_path
        with Resolver.from_datapacks(datapack_paths=[geo, path]) as resolver:
            assert resolver.domains == ["currency", "geo"]
            for options in (
                {},
                {"domain": "currency"},
                {"domain": ["currency", "geo"]},
            ):
                assert resolver.resolve_id("Novarian crown", **options) == (
                    "currency/NVC"
                )
                assert resolver.suggest("Novar", **options)[0].entity_id == (
                    "currency/NVC"
                )
            assert resolver.resolve_id("Kenya") == "country/KEN"
            assert resolver.resolve_id("Kenya", domain="currency") is None
            assert resolver.resolve_id("Novarian crown", domain="geo") is None
            typed = {"entity_types": ["currency"]}
            assert resolver.resolve_id("Kenya", context=typed) is None
            assert resolver.resolve_id("Novarian crown", context=typed) == (
                "currency/NVC"
            )
            found = resolver.parse("Kenya pays in Novarian crown")
            assert [mention.entity_id for mention in found.entities] == [
                "country/KEN",
                "currency/NVC",
            ]


@pytest.mark.parametrize("schema", ["custom.features.v1", "currency.features.v1"])
def test_datapack_of_an_unregistered_domain_opens(schema: str) -> None:
    with open_records(cache=False) as built:
        path = built._selection.bases[0].load_path
        manifest = path / "metadata.json"
        metadata = json.loads(manifest.read_text(encoding="utf-8"))
        metadata["feature_schema_version"] = schema
        manifest.write_text(json.dumps(metadata), encoding="utf-8")
        with Resolver.from_datapacks(datapack_paths=[path]) as resolver:
            check_answers(resolver)
            with resolver.augment(
                [{"name": "Novarian crown", "nick": "Novak"}],
                link_on=["name"],
                add_aliases="nick",
            ) as child:
                assert child.resolve_id("Novak") == "currency/NVC"


@pytest.mark.parametrize(
    "domain", ["my/currency", "geo.countries", "-currency", "currency\n"]
)
def test_an_invalid_domain_is_rejected_with_a_valid_namespace(domain: str) -> None:
    with pytest.raises(ValueError, match="domain"):
        Resolver.from_records(ROWS, name="title", domain=domain, namespace="money")
