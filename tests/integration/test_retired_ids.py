"""IDs of records that joined another record of the same thing."""

import shutil
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path

import pandas as pd
import pytest

import resolvekit
from resolvekit import EntityRecord, ResolutionContext, Resolver
from resolvekit._core.errors import DataModuleNotFoundError, GroupNotFoundError
from resolvekit._core.linking.retired import retired_ids
from resolvekit._core.module_registry import get_module_path
from resolvekit.capabilities import (
    Capability,
    Catalogue,
    Corrections,
    ForDomain,
    Match,
    Question,
    Reject,
)
from resolvekit.evals import Case, Dataset

DATA = Path(resolvekit.__file__).parent / "_data"
UNICEF = "org/oecd:provider:963"


@pytest.fixture(scope="module")
def auto() -> Iterator[Resolver]:
    with Resolver.auto(warm=False) as resolver:
        yield resolver


def test_every_replacement_ships_and_no_retired_id_does() -> None:
    shipped = set()
    for path in DATA.glob("*/*/entities.sqlite"):
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            shipped.update(
                row[0] for row in db.execute("SELECT entity_id FROM entities")
            )
    # The others are in a module that is downloaded.
    replacements = {row.replacement for row in retired_ids().values() if not row.module}
    assert replacements <= shipped
    assert not shipped & retired_ids().keys()


def test_no_undated_region_has_the_name_of_a_dated_record() -> None:
    """Such a copy answers for the dates on which the dated record does not exist."""
    dated, undated = {}, {}
    for path in DATA.glob("geo/*/entities.sqlite"):
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            for entity_id, name, has_dates in db.execute(
                "SELECT entity_id, value_norm,"
                " coalesce(valid_from, valid_until) IS NOT NULL"
                " FROM entities JOIN names USING (entity_id)"
            ):
                if has_dates:
                    dated[name] = entity_id
                elif entity_id.startswith("undata-geo/"):
                    undated[name] = entity_id
    assert "german democratic republic" in dated
    assert undated
    assert {name: undated[name] for name in dated.keys() & undated.keys()} == {}


@pytest.mark.parametrize(
    ("old_id", "entity_id"),
    [
        ("UN_Children_Fund", UNICEF),
        ("undata-geo/G00601300", UNICEF),
        ("dc/s/WorldBank", "undata-geo/G00700300"),
        ("c/s/2", "groups/OECD.DAC"),
        ("East_African_Community", "EastAfricanCommunity"),
        ("UNAGENCIES", "org/oecd:provider:992"),
        ("undata-geo/G00001180", "country/DDR"),
        ("undata-geo/G00003240", "country/SUN"),
        ("undata-geo/G00000800", "country/YMD"),
        ("undata-geo/G00406000", "groups/OECD"),
    ],
)
def test_an_old_id_finds_the_record_that_replaced_it(
    auto: Resolver, old_id: str, entity_id: str
) -> None:
    entity = auto.entity(old_id)
    assert entity is not None
    assert entity.entity_id == entity_id
    for text in (old_id, old_id.upper()):
        assert auto.resolve_id(text) == entity_id
    assert auto.resolve_id(old_id, from_system="dcid") == entity_id


def test_an_old_code_of_un_statistics_finds_the_record(auto: Resolver) -> None:
    for code, entity_id in {
        "undata-geo:G00500360": "EuropeanUnion",
        "undata-geo:G00003240": "country/SUN",
        "undata-geo:G00000800": "country/YMD",
    }.items():
        assert auto.resolve_id(code) == entity_id


def test_an_old_id_settles_a_name_with_the_same_text(auto: Resolver) -> None:
    peru = "org/oecd:agency:PER:10"  # An agency there has the name.
    assert auto.resolve_id("OSCE", context={"country": "PE"}) == peru
    for domain in (None, "org"):
        entity = auto.entity("OSCE", domain=domain)
        assert entity is not None
        assert entity.entity_id == "org/oecd:provider:978"
    answers = Corrections({"OSCE": peru, "UNDP": Reject("not used")})
    with Resolver.auto(capabilities=[answers], warm=False) as corrected:
        entity = corrected.entity("OSCE")
        assert entity is not None
        assert entity.entity_id == peru
        assert corrected.entity("UNDP") is None


def test_the_code_of_an_old_record_finds_its_replacement(auto: Resolver) -> None:
    # The provider record has the agency code 963:1 of UNICEF.
    assert auto.resolve_id("1022:4", from_system="oecd:agency") == UNICEF
    (match,) = auto.diagnostics.inspect("1022:4").exact_code_matches
    assert match.entity_id == UNICEF


class OldIds(Capability):
    def match(self, question: Question) -> Match:
        return Match(id="UN_Children_Fund")


def test_a_capability_can_answer_with_an_old_id(auto: Resolver) -> None:
    with auto.variant(capabilities=[*auto.capabilities, OldIds()]) as resolver:
        assert resolver.resolve_id("qqxzv") == UNICEF


def test_a_correction_can_name_an_old_id(auto: Resolver) -> None:
    corrections = Corrections({"Reviewed": "UN_Children_Fund"})
    with auto.variant(capabilities=[*auto.capabilities, corrections]) as resolver:
        assert resolver.resolve_id("Reviewed") == UNICEF


def test_a_parent_can_be_an_old_id(auto: Resolver) -> None:
    for parent in ("org/oecd:provider:1016", "GreenClimateFund"):
        result = auto.resolve_id(
            "Private Sector Facility",
            domain="org",
            context={"parent_ids": [parent]},
        )
        assert result == "org/oecd:agency:1016:2"


def test_the_context_keeps_the_parent_as_it_was_given(
    auto: Resolver, tmp_path: Path
) -> None:
    """A capability and a review file see the parent of the call, in every call."""
    context = {"parent_ids": ["org/oecd:provider:914"]}
    columns = {"parent_ids": pd.Series([context["parent_ids"]])}
    asked = []

    class Asked(Capability):
        def match(self, question: Question) -> None:
            asked.append(question.context.parent_ids)

    with auto.variant(capabilities=[*auto.capabilities, Asked()]) as resolver:
        resolver.resolve("zzz facility", context=context)
        fixed = resolver.bulk(values=["zzz facility"], context=context)
        by_row = resolver.bulk(values=["zzz facility"], context=columns)
    assert asked == [context["parent_ids"]] * len(asked)
    assert len(asked) >= 2
    for name, result in {"fixed": fixed, "by_row": by_row}.items():
        result.to_review(tmp_path / name)
    review = (tmp_path / "fixed").read_text()
    assert ",org/oecd:provider:914," in review
    assert (tmp_path / "by_row").read_text() == review


def test_a_candidate_can_be_an_old_id(auto: Resolver) -> None:
    old, older = "undata-geo/G00601300", "UN_Children_Fund"
    candidates = ["country/FRA", old, UNICEF]
    assert auto.snap(query="UNICEF", candidates=candidates) == old
    assert auto.snap(query="UNICEF", candidates=[older, *candidates]) == older
    entity = auto.snap(query="UNICEF", candidates=candidates, to=EntityRecord)
    assert entity.entity_id == UNICEF


def test_a_group_can_be_an_old_id(auto: Resolver) -> None:
    old = auto.group("undata-geo/G00500210")
    assert old.members() == auto.group("EastAfricanCommunity").members()


@pytest.mark.parametrize(
    ("system", "value"), [("dcid", "UN_Children_Fund"), ("oecd:agency", "1022:4")]
)
def test_augment_links_to_the_replacement_of_an_old_record(
    system: str, value: str
) -> None:
    with Resolver.auto(domains=["org"], warm=False) as org:
        report = org.augment(
            [{system: value, "mine": "m1"}],
            link_on=[system],
            add_codes=["mine"],
            return_report=True,
            cache=False,
        )
        with report.resolver as resolver:
            assert resolver.resolve_id("m1", from_system="mine") == UNICEF


def _with_pack(
    path: Path,
    *,
    domain: str,
    names: dict[str, str],
    links: Sequence[tuple[str, str, str]] = (),
    codes: Sequence[tuple[str, str]] = (),
    beside: Sequence[Path] = (),
    namespace: str = "mine",
) -> Resolver:
    """Open the bundled modules with a pack of the given entities and links.

    ``beside`` has the paths of other packs to open.
    """
    records = [{"id": f"x{n}", "name": name} for n, name in enumerate(names.values())]
    with Resolver.from_records(
        records, domain=domain, namespace=namespace, id="id", name="name", cache=False
    ) as built:
        shutil.copytree(built._selection.bases[0].load_path, path)
    with closing(sqlite3.connect(path / "entities.sqlite")) as db, db:
        for n, entity_id in enumerate(names):
            for table in ("entities", "names", "codes"):
                db.execute(
                    f"UPDATE {table} SET entity_id = ? WHERE entity_id = ?",
                    (entity_id, f"{namespace}/x{n}"),
                )
        db.executemany(
            "INSERT INTO relations (entity_id, relation_type, target_id)"
            " VALUES (?, ?, ?)",
            links,
        )
        db.executemany(
            "INSERT INTO codes (entity_id, system, value, value_norm)"
            " VALUES (?, 'dcid', ?, ?)",
            [(entity_id, value, value.lower()) for entity_id, value in codes],
        )
    modules = ["geo.countries", "geo.regions", "geo.continental_unions"]
    paths = [get_module_path(m) for m in (*modules, "org.institutions")]
    return Resolver.from_datapacks(datapack_paths=[*paths, *beside, path], warm=False)


def test_links_of_your_own_to_old_ids_mean_the_replacement(tmp_path: Path) -> None:
    links = [
        ("mine/a", "subsidiary_of", "UN_Children_Fund"),
        ("mine/b", "subsidiary_of", "World_Bank_IBRD"),
        ("mine/a", "contained_in", "undata-geo/G00500210"),
        ("mine/b", "member_of", "undata-geo/G00500210"),
        ("country/CHL", "member_of", "UN_Children_Fund"),
        ("country/PER", "contained_in", "UN_Children_Fund"),
        (UNICEF, "contained_in", "mine/a"),
    ]
    names = {"mine/a": "Field Office", "mine/b": "Field Office"}
    with _with_pack(tmp_path / "p", domain="org", names=names, links=links) as own:
        for parent in ("UN_Children_Fund", UNICEF):
            context = {"parent_ids": [parent]}
            assert own.resolve_id("Field Office", context=context) == "mine/a"
            rows = own.bulk(values=["Field Office"], context=context)
            assert rows[0].entity_id == "mine/a"
        for container in ("undata-geo/G00500210", "EastAfricanCommunity"):
            inside = {entity.entity_id for entity in own.within(container)}
            assert {"mine/a", "country/KEN"} <= inside
            assert "mine/b" in own.group(container).members()
        assert own.group(UNICEF).members() == ["country/CHL"]
        # Through UNICEF, to which only the old ID links Peru.
        countries = own.within("mine/a", entity_type="geo.country")
        assert [entity.entity_id for entity in countries] == ["country/PER"]


@pytest.mark.parametrize("parent", ["Neth_Antilles", "country/ANT"])
def test_every_filter_reads_a_retired_parent_as_its_replacement(
    tmp_path: Path, parent: str
) -> None:
    names = {"mine/a": "Zed Quay", "mine/b": "Zed Fort"}
    links = [(place, "contained_in", "Neth_Antilles") for place in names]
    context = {"parent_ids": [parent]}
    catalogues = []

    class Says(Capability):
        @contextmanager
        def open(self, catalogue: Catalogue) -> Iterator[Capability]:
            catalogues.append(catalogue)
            yield self

        def match(self, question: Question) -> Match:
            return Match(id="mine/b")

    with _with_pack(
        tmp_path / "p", domain="geo", names=names, links=links, codes=[("mine/a", "zq")]
    ) as own:
        assert own.resolve_id("Zed Quay", context=context) == "mine/a"
        assert own.resolve_id("zq", from_system="dcid", context=context) == "mine/a"
        rows = own.bulk(values=["zq"], from_system="dcid", context=context)
        assert rows[0].entity_id == "mine/a"
        asked = [Says(), ForDomain("org", [Says()])]
        with own.variant(capabilities=[*own.capabilities, *asked]) as resolver:
            # The filter keeps the stored owner and the answer of the capability.
            result = resolver.resolve("Zed Quay", context=context)
            assert result.is_ambiguous
            found = {candidate.entity_id for candidate in result.candidates}
            assert found == names.keys()
            question = Question("zq", ResolutionContext(**context))
            everywhere, in_org = (one.allowed(question) for one in catalogues)
            assert everywhere is not None and names.keys() <= everywhere
            # A parent that is a country leaves out the agencies of other donors.
            assert in_org is not None


def test_a_name_of_your_own_finds_what_links_to_the_old_id(tmp_path: Path) -> None:
    links = [("country/PER", "contained_in", "UN_Children_Fund")]
    path = tmp_path / "p"
    with _with_pack(
        path, domain="custom", names={UNICEF: "Zed Bloc"}, links=links
    ) as own:
        context = {"parent_ids": ["Zed Bloc"]}
        assert own.resolve_id("Peru", context=context) == "country/PER"


def test_a_link_to_an_old_id_counts_when_two_packs_hold_the_new_one(
    tmp_path: Path,
) -> None:
    other = tmp_path / "other"
    held = {"country/ANT": "Zed Fund"}
    _with_pack(other, domain="custom", names=held, namespace="other").close()
    names = {"mine/a": "Field Office"}
    links = [("mine/a", "contained_in", "Neth_Antilles")]
    path = tmp_path / "p"
    with _with_pack(
        path, domain="org", names=names, links=links, beside=[other]
    ) as own:
        inside = own.within("Netherlands Antilles")
        assert "mine/a" in {entity.entity_id for entity in inside}


@pytest.mark.parametrize("domain", ["custom", "org"])
def test_a_record_of_your_own_keeps_a_retired_id(tmp_path: Path, domain: str) -> None:
    for old_id in ("UN_Children_Fund", "dc/s/WorldBank"):
        path = tmp_path / old_id.replace("/", "-")
        with _with_pack(
            path, domain=domain, names={old_id: "Zed Fund"}, codes=[(old_id, old_id)]
        ) as own:
            entity = own.entity(old_id)
            assert entity is not None
            assert entity.canonical_name == "Zed Fund"
            assert own.resolve_id(old_id) == old_id
            assert own.resolve_id(old_id, from_system="dcid") == old_id


def test_a_link_to_a_record_of_your_own_does_not_mean_a_replacement(
    tmp_path: Path,
) -> None:
    old_id, group_id = "undata-geo/G00500210", "EastAfricanCommunity"
    names = {old_id: "Zed Fund", "mine/a": "Field Office"}
    links = [("mine/a", "contained_in", old_id)]
    with _with_pack(tmp_path / "p", domain="org", names=names, links=links) as own:
        with pytest.raises(GroupNotFoundError):
            own.group(old_id)
        assert [entity.entity_id for entity in own.within(old_id)] == ["mine/a"]
        assert "mine/a" not in {entity.entity_id for entity in own.within(group_id)}
        in_own = {"parent_ids": [old_id]}
        assert own.resolve_id("Kenya", context=in_own) is None


def test_an_evaluation_names_the_replacement_of_an_expected_id(auto: Resolver) -> None:
    case = Case("UNICEF", expected="UN_Children_Fund", id="old")
    report = Dataset(cases=[case], pack_id="org").evaluate(auto)
    assert report.rows[0].passed is False
    assert UNICEF in report.rows[0].issues[0]


@pytest.mark.parametrize("module", ["org.providers", "org.lenders"])
def test_an_old_module_name_raises_an_error_with_the_new_name(module: str) -> None:
    with pytest.raises(DataModuleNotFoundError, match=r"org\.institutions"):
        Resolver.from_modules(module_ids=[module])


@pytest.mark.parametrize(
    "kind", ["org.development_finance_provider", "org.lending_entity"]
)
def test_an_old_type_raises_an_error_with_the_new_name(
    auto: Resolver, kind: str
) -> None:
    for call in (
        lambda: auto.resolve("UNICEF", prefer_types=kind),
        lambda: auto.resolve("UNICEF", context={"entity_types": [kind]}),
        lambda: auto.suggest("UNI", entity_type=kind),
        lambda: auto.within("EU", entity_type=[kind]),
    ):
        with pytest.raises(ValueError, match=r"org\.institution\b"):
            call()
