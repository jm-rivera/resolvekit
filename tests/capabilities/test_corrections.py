"""Corrections, the capability that holds the answers a person has checked."""

import csv
import warnings
from pathlib import Path

import pandas as pd
import pytest

from resolvekit import Resolver, ResolverSpec
from resolvekit._core.errors import CorrectionsError
from resolvekit._core.model import ReasonCode, ResolutionStatus
from resolvekit.capabilities import (
    Capability,
    Corrections,
    DefaultMatching,
    ForDomain,
    Match,
    Reject,
)
from resolvekit.specs import Modules

COG, COD, FRANCE, KENYA = "country/COG", "country/COD", "country/FRA", "country/KEN"
NO_MATCH = ResolutionStatus.NO_MATCH
REJECTED = (ReasonCode.CAPABILITY_REJECTED,)


@pytest.fixture(scope="module", params=["one domain", "several"])
def base(request):
    domains = ["geo"] if request.param == "one domain" else ["geo", "org"]
    with Resolver.auto(domains=domains, warm=False) as resolver:
        yield resolver


def with_corrections(base: Resolver, *corrections: Capability) -> Resolver:
    return base.variant(capabilities=[*base.capabilities, *corrections])


def read(path: Path, text: str, **options: bool) -> Corrections:
    file = path / "corrections.csv"
    file.write_text(text, encoding="utf-8")
    return Corrections.from_csv(file, **options)


@pytest.mark.parametrize(
    "text",
    [
        "value\tchosen\tnote\nCongo\tcountry/COG\ta river\n",
        "Value,Chosen, NOTE\nCongo,country/COG,a river\n",
        "Value;ENTITY_ID;note\nCongo;country/COG;a river\n",
    ],
)
def test_a_file_as_a_spreadsheet_or_a_person_writes_it(tmp_path, text):
    [row] = read(tmp_path, text).rows
    assert (row["value"], row["chosen"]) == ("Congo", COG)


def test_capitals_in_the_names_of_context_columns_do_not_count(tmp_path):
    header = "VALUE,From_System,Context.Country,Context.Attributes.Level,Chosen"
    [row] = read(tmp_path, f"{header}\nCongo,iso3,FR,2,country/COG\n").rows
    assert row == {
        "value": "Congo",
        "from_system": "iso3",
        "context.country": "FR",
        "context.attributes.Level": "2",
        "chosen": COG,
    }


def test_a_review_file_with_capitals_keeps_an_answer_with_its_context(base, tmp_path):
    path = tmp_path / "review.csv"
    rows = base.bulk(["zzqx"], context={"country": "FR"}, on_no_match="null")
    rows.to_review(path)
    columns = path.read_text(encoding="utf-8-sig").splitlines()[0].split(",")
    cells = {"value": "zzqx", "context.country": "FR", "chosen": COG, "Status": "done"}
    # A column that a person added keeps its name beside the one of the format.
    header = [*map(str.capitalize, columns), "status"]
    line = [cells.get(name, "") for name in [*columns, "Status"]]
    path.write_text(f"{','.join(header)}\n{','.join(line)}\n", encoding="utf-8")

    rows.to_review(path)
    with path.open(newline="", encoding="utf-8-sig") as file:
        [row] = csv.DictReader(file)
    assert set(row) == {*columns, "Status"}
    [answer] = Corrections.from_csv(path).rows
    assert answer == {"value": "zzqx", "context.country": "FR", "chosen": COG}


def test_a_column_of_a_file_written_by_hand_keeps_its_cells(base, tmp_path):
    path = tmp_path / "answers.csv"
    path.write_text("Value,chosen,Status\nzzqx,IGNORE,checked by Ann\n")
    base.bulk(["zzqx"], on_no_match="null").to_review(path)
    with path.open(newline="", encoding="utf-8-sig") as file:
        [row] = csv.DictReader(file)
    assert row["Status"] == "checked by Ann"
    assert row["status"] == "no_match"


def test_a_file_that_is_not_utf_8_is_named(tmp_path):
    path = tmp_path / "answers.csv"
    path.write_text("value,chosen\nCôte,country/CIV\n", encoding="cp1252")
    with pytest.raises(ValueError, match=r"answers\.csv") as raised:
        Corrections.from_csv(path)
    assert not isinstance(raised.value, UnicodeError)


def test_every_method_follows_the_answers(base):
    corrections = Corrections(
        {"Congo": COG, "France": KENYA, "Kenya": Reject("a river"), "n/a": FRANCE}
    )
    with with_corrections(base, corrections) as resolver:
        for text, entity_id in (("Congo", COG), ("France", KENYA), ("n/a", FRANCE)):
            found = resolver.resolve(text)
            assert found.entity_id == entity_id
            assert [each.entity_id for each in found.candidates] == [entity_id]
            assert resolver.bulk(values=[text])[0].entity_id == entity_id
        assert resolver.resolve_id("FR", from_system="iso2") == FRANCE
        assert resolver.resolve_id("France", from_system="iso2") == KENYA
        assert resolver.entity("France").entity_id == KENYA
        assert resolver.entity("France", from_system="iso2").entity_id == KENYA
        assert resolver.entity("Kenya", from_system="iso2") is None

        rejected = resolver.resolve("Kenya")
        assert (rejected.status, rejected.reasons) == (NO_MATCH, REJECTED)
        assert "a river" in rejected.explain().as_text()

        [found] = resolver.parse("Grants to Congo and Kenya").entities
        assert (found.surface, found.entity_id) == ("Congo", COG)
        names = ["Congo", "Congo-Brazzaville"]
        groups = resolver.group_of(names, source="OECD Non-DAC providers")
        assert groups[0] == groups[1]


def test_capitals_and_spaces_count_only_beside_an_exact_text(base):
    corrections = Corrections({"Congo": COG, "CONGO": COD, "Côte  d'Or": FRANCE})
    with with_corrections(base, corrections) as resolver:
        answers = {
            "Congo": COG,
            "CONGO": COD,
            "COTE D'OR": None,
            " co\u0302te d'or": FRANCE,
        }
        for text, entity_id in answers.items():
            assert resolver.resolve_id(text) == entity_id
        # Two spellings disagree, so neither decides a third one.
        assert resolver.resolve("congo").status is ResolutionStatus.AMBIGUOUS


def test_a_leading_article_does_not_count(base):
    corrections = Corrections(
        {
            "Gambia": Reject(),
            "Congo": COG,
            "UK": FRANCE,
            "The Congo": COD,
            "the  Zork": KENYA,
        }
    )
    text = "Aid to the Gambia, the UK, Congo and the  Congo"
    with with_corrections(base, corrections) as resolver:
        for parsed in (resolver.parse(text), resolver.parse_bulk(values=[text])):
            linked = [entity.entity_id for entity in parsed.entities]
            assert linked == [FRANCE, COG, COD]
        assert resolver.resolve("The Gambia").reasons == REJECTED
        assert resolver.resolve_id("Zork") == KENYA
        assert resolver.resolve_id("CONGO") == COG
        assert resolver.resolve_id("THE CONGO") == COD


def test_groups_follow_an_answer_for_a_number(base):
    corrections = Corrections({"999": FRANCE, "888": Reject()})
    with with_corrections(base, corrections) as resolver:
        members = resolver.group("EU")
        assert members.contains(["999", "Kenya"]) == [True, False]
        with pytest.warns(UserWarning):
            assert members.contains(["888"]) == [False]
        with pytest.raises(ValueError, match="777"):
            members.contains(["999", "777"])


CONTEXTS = """\
value,context.country,context.as_of,from_system,chosen
Ministry,CZE,,,country/CZE
Ministry,FR,,,country/FRA
Ministry,FR,2020-01-01,,IGNORE
Ministry,,,,country/KEN
Congo,,,iso3,country/COG
Twin,FR,,,country/FRA
Twin,,2020-01-01,,country/DEU
"""


@pytest.mark.parametrize(
    ("text", "options", "entity_id"),
    [
        ("Ministry", {}, KENYA),
        ("Ministry", {"context": {"as_of": "2020-01-01"}}, KENYA),
        ("Ministry", {"context": {"country": "CZ"}}, "country/CZE"),
        ("Ministry", {"context": {"country": "FR"}}, FRANCE),
        ("Ministry", {"context": {"country": "FR", "as_of": "2021-01-01"}}, FRANCE),
        ("Ministry", {"context": {"country": "FR", "as_of": "2020-01-01"}}, None),
        ("Congo", {"from_system": "iso3"}, COG),
        ("Twin", {}, None),
    ],
)
def test_the_answer_with_the_most_context_applies(
    base, tmp_path, text, options, entity_id
):
    with with_corrections(base, read(tmp_path, CONTEXTS)) as resolver:
        assert resolver.resolve_id(text, **options) == entity_id
        assert resolver.resolve("Congo").status is ResolutionStatus.AMBIGUOUS


def test_answers_with_different_contexts_can_both_apply(base, tmp_path):
    context = {"country": "FR", "as_of": "2020-01-01"}
    with with_corrections(base, read(tmp_path, CONTEXTS)) as resolver:
        [row] = resolver.bulk(values=["Twin"], context=context, on_error="null").source
    assert row.reasons == (ReasonCode.CAPABILITY_FAILED,)
    assert "row 7 and row 8" in row.explain().as_text()


def test_a_filter_of_the_call_still_applies(base, tmp_path):
    context, path = {"parent_ids": ["Europe"]}, tmp_path / "review.csv"
    with with_corrections(base, Corrections({"Congo": COG})) as resolver:
        rows = resolver.bulk(values=["Congo"], context=context)
        assert rows[0].reasons == (ReasonCode.FILTERED_BY_CONSTRAINT,)
        rows.to_review(path)
    assert [row["match_reason"] for row in reviewed(path)] == ["filtered_by_constraint"]


def test_corrections_win_over_other_capabilities():
    class Register(Capability):
        def match(self, question):
            return Match(id=KENYA)

    with Resolver.auto(
        domains=["geo", "org"],
        warm=False,
        capabilities=[
            DefaultMatching(),
            Register(),
            ForDomain("geo", [Corrections({"Congo": COG})]),
        ],
    ) as resolver:
        assert resolver.resolve_id("Congo") == COG
        assert resolver.resolve_id("zzqx") == KENYA


def test_a_reranker_is_not_asked_about_an_answer(base):
    asked = []

    class Reranker(Capability):
        def rerank(self, question):
            asked.append(question.text)
            return Reject()

    corrections = Corrections({"Congo": COG, "Frnace": FRANCE, "Kenia": Reject()})
    with with_corrections(base, Reranker(), corrections) as resolver:
        texts = ["Congo", "Frnace", "Kenia", "Germny"]
        rows = resolver.bulk(values=texts)
        for found in (rows, [resolver.resolve(text) for text in texts]):
            assert [row.entity_id for row in found] == [COG, FRANCE, None, None]
        [linked] = resolver.parse("Grants to Congo").entities
        assert linked.entity_id == COG
    assert set(asked) == {"Germny"}


def test_unknown_ids_raise_when_the_resolver_opens(base, tmp_path):
    text = "value,chosen\nA,COG\nB,\nC,Kenya\nD,country/KENN\nE,country/FRA\nF,zzqx\n"
    with pytest.raises(CorrectionsError) as raised:
        with_corrections(base, read(tmp_path, text))
    assert raised.value.offenders == ["COG", "Kenya", "country/KENN", "zzqx"]
    lines = str(raised.value).splitlines()
    for place, nearest in (("row 2", COG), ("row 4", KENYA), ("row 5", KENYA)):
        assert any(place in line and nearest in line for line in lines)

    with with_corrections(base, read(tmp_path, text, strict=False)) as resolver:
        assert resolver.resolve("A").status is NO_MATCH
        assert resolver.resolve_id("E") == FRANCE


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("value,chosen\nX,a/1\nX,a/2\n", ["row 2", "row 3"]),
        (
            "value,context.country,chosen\nX,CZ,a/1\nY,,a/1\nX,cze,a/2\n",
            ["row 2", "row 4"],
        ),
        ("value,context.county,chosen\nX,FR,a/1\n", ["row 2", "context.county"]),
        ("value,context.country,chosen\nX,France,a/1\n", ["row 2", "France"]),
        ("value,context.as_of,chosen\nX,31/12/2020,a/1\n", ["row 2", "31/12/2020"]),
        ("value,chosen\n ,a/1\n", ["row 2"]),
        # The number is the one that a spreadsheet shows.
        ("value,chosen\n\nY,a/1\n\n ,a/1\n", ["row 5"]),
        (
            "value,context.country,Context.country,chosen\nX,FR,,a/1\n",
            ["context.country"],
        ),
        ("name,chosen\nX,a/1\n", ["value"]),
    ],
)
def test_a_file_that_cannot_be_followed_is_refused(tmp_path, text, names):
    with pytest.raises(ValueError) as raised:
        read(tmp_path, text)
    assert all(name in str(raised.value) for name in names)


def test_an_answer_is_an_id_or_a_reject():
    with pytest.raises(TypeError):
        Corrections({"X": None})  # type: ignore[dict-item]  # invalid
    with pytest.raises(ValueError):
        Corrections({"X": " "})


@pytest.mark.parametrize(
    "text",
    [
        "value,entity_id\nX,IGNORE\nY, country/FRA \n",
        "value,entity_id\nX,\nY,country/FRA\n",
        "value,entity_id\nX,\nY,country/FRA\n,IGNORE\n,\n",
        "value;chosen;owner\nX;ignore;Ana\nZ;;Ana\nY;country/FRA;\n",
        # A spreadsheet can leave out empty cells at the end, or add some.
        "value,chosen,,\nX,IGNORE,,\nZ\nY,country/FRA\n",
    ],
)
def test_older_files_and_other_columns_are_read(tmp_path, text):
    found = read(tmp_path, text)
    assert found == Corrections({"X": Reject(), "Y": FRANCE})
    assert len(found) == 2


def test_the_written_file_gives_the_same_answers(tmp_path):
    first = read(tmp_path, CONTEXTS + "Côte,,,,ignore\n")
    first.to_csv(tmp_path / "written.csv")
    assert Corrections.from_csv(tmp_path / "written.csv") == first


def test_a_recipe_and_a_bundle_keep_the_answers(tmp_path):
    corrections = read(tmp_path, CONTEXTS + "Kenya,,,,IGNORE\n")
    spec = ResolverSpec(
        sources=[Modules("geo.countries")],
        capabilities=[DefaultMatching(), corrections],
    )
    saved = ResolverSpec.model_validate_json(spec.model_dump_json())
    with Resolver.from_spec(spec) as resolver:
        # Where the rows were read is no setting.
        assert "_numbers" not in repr(resolver.profile)
        fingerprint = resolver.fingerprint()
        with resolver.snapshot() as snapshot:
            snapshot.export(tmp_path / "bundle")
    for opened in (
        Resolver.from_spec(saved),
        Resolver.from_bundle(tmp_path / "bundle", strict=True),
    ):
        with opened as resolver:
            context = {"country": "CZ"}
            assert resolver.resolve_id("Ministry", context=context) == "country/CZE"
            assert resolver.resolve("Kenya").reasons == REJECTED
            assert resolver.fingerprint() == fingerprint


def test_the_removed_names_say_what_to_use(base):
    options = {"crosswalk": {"Congo": COG}}
    with pytest.raises(TypeError, match="Corrections"):
        base.bulk(values=["Congo"], **options)
    with pytest.raises(AttributeError, match="Corrections"):
        base.bulk(values=["France"]).to_crosswalk()
    with pytest.raises(ImportError, match="Corrections"):
        from resolvekit import Crosswalk  # noqa: F401  # the import is the test
    with pytest.raises(ImportError, match="CorrectionsError"):
        from resolvekit.errors import CrosswalkError  # noqa: F401  # as above


# The review file


def reviewed(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def fill_in(path: Path, *answers: str) -> None:
    rows = reviewed(path)
    for row, chosen in zip(rows, answers, strict=True):
        row["chosen"] = chosen
    pd.DataFrame(rows).to_csv(path, index=False, encoding="utf-8")


def test_a_review_points_out_answers_that_new_data_makes_doubtful(tmp_path):
    path = tmp_path / "review.csv"

    def review_again() -> dict[str, dict[str, str]]:
        answers = Corrections.from_csv(path, strict=False)
        rows = [{"id": "1", "name": "Aster"}, {"id": "9", "name": "Acme"}]
        with Resolver.from_records(
            rows, name="name", id="id", capabilities=[answers]
        ) as resolver:
            resolver.bulk(values=["Birch", "Acme", "Acne"]).to_review(path)
        return {row["value"]: row for row in reviewed(path)}

    path.write_text(
        "value,status,match_reason,cand_1_id,chosen\n"
        "Birch,no_match,,,custom/2\nAcme,no_match,,,IGNORE\nAcne,no_match,,,IGNORE\n"
    )
    rows = review_again()
    assert rows["Birch"]["match_reason"] == "capability_unknown_entity"
    assert rows["Birch"]["chosen"] == "custom/2"
    assert rows["Acme"]["match_reason"] == "capability_rejected"
    assert (rows["Acme"]["cand_1_id"], rows["Acme"]["chosen"]) == ("custom/9", "IGNORE")
    # "Acne" is only close to a stored name.
    assert rows["Acne"]["match_reason"] == rows["Acne"]["cand_1_id"] == ""

    # The reviewer keeps the answer, and is not asked about the same record again.
    path.write_text(path.read_text("utf-8-sig").replace("capability_rejected", ""))
    assert review_again()["Acme"]["match_reason"] == ""

    # An ID that is loaded makes the first answer good again.
    path.write_text(path.read_text("utf-8-sig").replace("custom/2", "custom/1"))
    assert review_again()["Birch"]["match_reason"] == ""


def test_a_review_points_out_the_row_that_answered_a_context(tmp_path):
    path = tmp_path / "review.csv"
    path.write_text(
        "value,context.country,context.as_of,match_reason,note,chosen\n"
        "Birch,FRA,,,,country/XX2\nBirch,,2020-01-01,,,country/XX3\n"
        "Birch,,2021-01-01,,,country/XX4\nFrance,,,,,IGNORE\nFrance,FR,,,ask Ana,\n"
    )
    answers = Corrections.from_csv(path, strict=False)
    with Resolver.auto(domains=["geo"], capabilities=[answers]) as resolver:
        resolver.bulk(
            values=["Birch", "Birch", "Birch", "France", "France"],
            context={
                "country": pd.Series(["FR", None, None, None, "FR"]),
                "as_of": pd.Series(
                    [None, "2020-01-01", "2021-01-01", "2020-01-01", None]
                ),
            },
        ).to_review(path)
        # Kenya leaves France out, which says nothing about the name.
        resolver.bulk(["France"], context={"country": "KE"}).to_review(path)
    reasons = [row["match_reason"] for row in reviewed(path)]
    assert reasons == [*["capability_unknown_entity"] * 3, "capability_rejected", ""]


def test_a_filled_review_answers_the_same_rows(tmp_path):
    path, name = tmp_path / "review.csv", "Ministry of Health"
    call = {
        "values": [name] * 3,
        "context": {"country": pd.Series(["KE", "FR", "KE"])},
    }
    chosen = "org/oecd:agency:AZE:8"
    with Resolver.auto(domains=["org"], warm=False) as ministries:
        ministries.bulk(**call).to_review(path)
        assert [row["context.country"] for row in reviewed(path)] == ["KE", "FR"]

        fill_in(path, chosen, "IGNORE")
        corrections = Corrections.from_csv(path)
        with with_corrections(ministries, corrections) as resolver:
            rows = resolver.bulk(**call)
            assert [row.entity_id for row in rows] == [chosen, None, chosen]
            # Nobody has to be told about a text that a person has ruled out.
            with warnings.catch_warnings(action="error"):
                names = resolver.bulk(**call, to="name", fill_value="?")
            assert names == [name, None, name]
            assert resolver.bulk(**call, to="name", on_no_match="raise") == names
            rows.to_review(tmp_path / "none.csv")
            assert reviewed(tmp_path / "none.csv") == []
            # A call without the country asks another question.
            resolver.bulk(values=[name]).to_review(path)
    assert [(row["context.country"], row["chosen"]) for row in reviewed(path)] == [
        ("KE", chosen),
        ("FR", "IGNORE"),
        ("", ""),
    ]


def test_every_part_of_a_context_is_written_and_read_back(tmp_path):
    path = tmp_path / "review.csv"
    context = {
        "entity_types": ["geo.country"],
        "attributes": {"level": 1.0, "Sex": ("F", "M")},
        "hints": {"donor": "DAC"},
    }

    class Reads(Capability):
        hint_keys = frozenset({"donor"})

        def match(self, question):
            return None

    rows = [{"id": "a", "name": "Atlantis", "level": 1, "Sex": "F"}]
    with Resolver.from_records(
        rows,
        id="id",
        name="name",
        attrs=["level", "Sex"],
        entity_type="geo.country",
        capabilities=[DefaultMatching(), Reads()],
        cache=False,
    ) as resolver:
        call = {"values": ["Atlantida"], "context": context}
        resolver.bulk(**call, on_error="raise").to_review(path)
        [row] = reviewed(path)
        cells = {k: v for k, v in row.items() if k.startswith("context.")}
        assert cells == {
            "context.entity_types": "geo.country",
            "context.attributes.Sex": "F|M",
            "context.attributes.level": "1",
            "context.hints.donor": "DAC",
        }
        # The order of several values does not count.
        row |= {"context.attributes.Sex": "M|f"}
        pd.DataFrame([row | {"chosen": "custom/a"}]).to_csv(path, index=False)
    # The answers read the hint themselves.
    with Resolver.from_records(
        rows,
        id="id",
        name="name",
        attrs=["level", "Sex"],
        entity_type="geo.country",
        capabilities=[DefaultMatching(), Corrections.from_csv(path)],
        cache=False,
    ) as resolver:
        [found] = resolver.bulk(**call)
        assert found.reasons == (ReasonCode.CAPABILITY_MATCH,)
        other = {**context, "hints": {"donor": "other"}}
        assert resolver.resolve("Atlantida", context=other).is_spelling_correction


def test_a_rewritten_cell_asks_the_same_question(tmp_path):
    path, name = tmp_path / "review.csv", "Ministry of Health"
    with Resolver.auto(domains=["org"], warm=False) as resolver:
        rows = resolver.bulk(values=[name], context={"country": "KE"})
        rows.to_review(path)
        [row] = reviewed(path)
        filled = row | {"context.country": "ken", "note": "ask Ana", "status": "old"}
        pd.DataFrame([filled]).to_csv(path, index=False)
        rows.to_review(path)
    [row] = reviewed(path)
    assert (row["context.country"], row["status"]) == ("ken", "ambiguous")


def test_the_code_system_is_part_of_the_question(base, tmp_path):
    path = tmp_path / "review.csv"
    call = {"values": ["UK"], "from_system": "iso2", "context": {"country": "GB"}}
    base.bulk(**call).to_review(path)
    [row] = reviewed(path)
    cells = (row["value"], row["from_system"], row["context.country"])
    assert cells == ("UK", "iso2", "GB")
    row |= {"from_system": "ISO2", "chosen": "country/GBR"}
    pd.DataFrame([row]).to_csv(path, index=False)
    with with_corrections(base, Corrections.from_csv(path)) as resolver:
        assert resolver.bulk(**call, to="iso3") == ["GBR"]
