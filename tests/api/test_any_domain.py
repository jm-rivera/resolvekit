"""A domain without a pack of its own uses the generic rules under its own name."""

import json
import sqlite3
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

import resolvekit as rk
from resolvekit import ResolutionStatus, Resolver, ResolverSpec
from resolvekit.capabilities import (
    DefaultMatching,
    ExactMatching,
    ForDomain,
)
from resolvekit.errors import ModuleConflictError, ResolverClosedError
from resolvekit.specs import Column, Modules, Overlay, RecordSource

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
    return Resolver.from_spec(ResolverSpec(sources=[source]), inputs={"rows": ROWS})


def open_with_overlay() -> Resolver:
    spec = ResolverSpec(
        sources=[RecordSource("rows", name="title", id="code", domain="currency")],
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
    assert resolver.entity("Zd", from_system="sign") == entity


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
        ForDomain("currency", [ExactMatching()]),
    ]
    with open_records(capabilities=selection) as resolver:
        profile = resolver.profile.for_domain("currency")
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


PROJECTS = [
    {"code": "P1", "title": "Harbour bridge", "ref": "HB-1", "kind": "transport"},
    {"code": "P2", "title": "Upland school", "ref": "US-2", "kind": "education"},
]
PLACES = [{"code": "P9", "title": "Quillon Bay", "ref": "QB-9", "kind": "geo.port"}]


def project_table(input: str = "projects", **options) -> RecordSource:
    return RecordSource(
        input,
        name="title",
        id="code",
        codes=["ref"],
        entity_type=Column("kind"),
        **{"domain": "projects", **options},
    )


def check_countries_and_projects(resolver: Resolver) -> None:
    assert resolver.domains == ["geo", "projects"]
    for text, pack_id, entity_id in (
        ("Kenya", "geo", "country/KEN"),
        ("KEN", "geo", "country/KEN"),
        ("Harbour bridge", "projects", "projects/P1"),
        ("Harbuor bridge", "projects", "projects/P1"),
        ("US-2", "projects", "projects/P2"),
        ("Quillon Bay", "geo", "places/P9"),
    ):
        result = resolver.resolve(text)
        assert (result.pack_id, result.entity_id) == (pack_id, entity_id), text
    assert resolver.resolve("Weather balloon").status is ResolutionStatus.NO_MATCH

    assert resolver.resolve("Kenya", to="iso3") == "KEN"
    assert resolver.resolve("Upland school", to="ref") == "US-2"
    names = ["Kenya", "Upland school"]
    assert resolver.bulk(values=names, to=["ref", "iso3"]) == ["KEN", "US-2"]

    found = resolver.parse("The Harbour bridge in Kenya")
    assert [(e.pack_id, e.entity_id) for e in found.entities] == [
        ("projects", "projects/P1"),
        ("geo", "country/KEN"),
    ]
    assert resolver.suggest("Harbour")[0].entity_id == "projects/P1"
    assert resolver.suggest("Keny")[0].entity_id == "country/KEN"
    assert resolver.snap(query="kenya", candidates=names) == "country/KEN"
    assert resolver.snap(query="upland schol", candidates=names) == "projects/P2"

    types = resolver.available_entity_types()
    assert {"geo.country", "geo.port", "transport", "education"} <= types
    assert not types & {"geo", "projects"}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        for kind, entity_id in (("geo.country", None), ("transport", "projects/P1")):
            typed = {"entity_types": [kind]}
            assert resolver.resolve_id("Harbour bridge", context=typed) == entity_id
    for kind in ("transprot", "geo.contry"):
        with pytest.warns(UserWarning, match=kind):
            resolver.resolve("Kenya", context={"entity_types": [kind]})


def test_a_failing_table_does_not_stop_a_lookup_in_another_domain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail() -> None:
        raise sqlite3.OperationalError("disk I/O error")

    table = RecordSource("t", name="n", id="id", domain="projects", cache=False)
    recipe = ResolverSpec(sources=[Modules("geo.countries"), table])
    with Resolver.from_spec(recipe, inputs={"t": [{"n": "Kenya", "id": 1}]}) as both:
        monkeypatch.setattr(
            both._runner.store_for_domain("projects"), "_connection", fail
        )
        for options in (
            {"prefer_types": "geo.country"},
            {"context": {"entity_types": ["geo.country"]}},
        ):
            assert both.resolve_id("Kenya", domain="geo", **options) == "country/KEN"
        monkeypatch.undo()
    with pytest.raises(ResolverClosedError):
        both.available_entity_types()


@pytest.mark.parametrize("cache", [True, False])
def test_a_recipe_opens_modules_and_tables_together(
    tmp_path: Path, cache: bool
) -> None:
    spec = ResolverSpec(
        sources=[
            project_table(cache=cache),
            Modules("geo.countries"),
            project_table("places", domain="geo", namespace="places", cache=cache),
        ]
    )
    recipe = ResolverSpec.model_validate_json(spec.model_dump_json())
    assert recipe == spec
    inputs = {"projects": PROJECTS, "places": PLACES}
    with Resolver.from_spec(recipe, inputs=inputs) as resolver:
        check_countries_and_projects(resolver)
        fingerprint = resolver.fingerprint()
        tables_first = sorted(spec.sources, key=lambda source: source.type == "modules")
        reordered = ResolverSpec(sources=tables_first)
        with Resolver.from_spec(reordered, inputs=inputs) as same:
            assert same.fingerprint() == fingerprint
        with resolver.variant(capabilities=[ExactMatching()]) as exact:
            assert exact.resolve_id("Harbour bridge") == "projects/P1"
            assert exact.resolve_id("Harbuor bridge") is None
        with pytest.raises(ValueError, match="multiple domains"):
            resolver.augment([{"name": "Kenya"}], link_on=["name"])
        with resolver.snapshot() as snapshot:
            with snapshot.open() as reopened:
                check_countries_and_projects(reopened)
            snapshot.export(tmp_path / "bundle")
        built = [pack.load_path for pack in resolver._selection.packs[1:]]
    assert [path.exists() for path in built] == [cache, cache]
    with Resolver.from_bundle(tmp_path / "bundle", strict=True) as deployed:
        assert deployed.fingerprint() == fingerprint
        check_countries_and_projects(deployed)


def test_sources_of_one_domain_take_an_overlay() -> None:
    extra = {"code": "P3", "title": "Copper Finch depot", "ref": "HB-3", "kind": "x"}
    spec = ResolverSpec(
        sources=[project_table(), project_table("more", namespace="later")],
        overlays=[Overlay("nicknames", link_on=["ref"], add_aliases="nick")],
    )
    inputs = {
        "projects": PROJECTS,
        "more": [extra],
        "nicknames": [{"ref": "HB-1", "nick": "Old"}, {"ref": "HB-3", "nick": "New"}],
    }
    with Resolver.from_spec(spec, inputs=inputs) as resolver:
        assert resolver.domains == ["projects"]
        assert resolver.resolve_id("Old") == "projects/P1"
        assert resolver.resolve_id("New") == "later/P3"
        with resolver.augment(
            [{"ref": "HB-3", "nick": "Newest"}], link_on=["ref"], add_aliases="nick"
        ) as child:
            assert child.resolve_id("Newest") == "later/P3"


def test_sources_that_share_an_entity_id_are_refused(tmp_path: Path) -> None:
    table = project_table(domain="geo", namespace="country", cache=False)
    rows = [{"code": "KEN", "title": "Kenya", "ref": "K", "kind": "geo.country"}]
    with pytest.raises(ModuleConflictError):
        Resolver.from_spec(
            ResolverSpec(sources=[Modules("geo.countries"), table]),
            inputs={"projects": rows},
        )
