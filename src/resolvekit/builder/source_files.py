"""Read and check the data files of the builder that people edit.

``read_source`` loads a file into a Pydantic model. All mistakes in the file are reported
together in a ``SourceFileError``, each on one line with the file, the place in it, the
value and what to do. ``shared_name_problems`` compares the names that the files add with
those of the other records in the packs.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Any, NamedTuple

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
)

from resolvekit._core.util.normalization import (
    NormalizationError,
    TextNormalizer,
    fold_for_match,
)
from resolvekit.builder.sqlite.context import connect_sqlite

_normalize = TextNormalizer().normalize


class SourceFileError(ValueError):
    """The source files break one or more rules.

    Attributes:
        problems: One line per broken rule.
    """

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("\n".join(self.problems))


class SourceModel(BaseModel):
    """A part of a source file. An unknown field is an error."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


def _check_name(value: str) -> str:
    if value != value.strip():
        raise ValueError(f"{value!r} starts or ends with a space. Remove it")
    try:
        _normalize(value)
    except NormalizationError:
        raise ValueError(f"{value!r} has nothing that a query can match") from None
    return value


def _check_language(value: object) -> object:
    """Accept the ISO 639 code of a language, with two letters if it has such a code."""
    import pycountry

    if not isinstance(value, str):
        # YAML reads an unquoted ``no`` as false.
        raise ValueError(f"{value!r} is not text. Put the language code in quotes")
    base = value.replace("_", "-").partition("-")[0]
    if base != value:
        raise ValueError(
            "tags with a script or region are not taken. Write the language code "
            f"alone, such as {base!r}"
        )
    languages = pycountry.languages
    language = languages.get(alpha_2=value) or languages.get(alpha_3=value)
    if language is None:
        try:
            language = languages.lookup(value)
        except LookupError:
            raise ValueError(
                "unknown language code. Use the ISO 639 code, such as fr"
            ) from None
    code = getattr(language, "alpha_2", language.alpha_3)
    if value != code:
        raise ValueError(f"unknown language code. Write {code!r} for {language.name}")
    return value


def _check_date(value: str) -> str:
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        parsed = None
    if parsed is None or parsed.isoformat() != value:
        raise ValueError(f"{value!r} is not a date. Write it as YYYY-MM-DD")
    return value


Name = Annotated[str, AfterValidator(_check_name)]
Names = Annotated[tuple[Name, ...], Field(min_length=1)]
LanguageCode = Annotated[str, BeforeValidator(_check_language)]
NamesByLanguage = Annotated[dict[LanguageCode, Names], Field(min_length=1)]
IsoDate = Annotated[str, AfterValidator(_check_date)]
EntityId = Annotated[str, Field(min_length=1)]
# At least two records that have one name.
Sharers = Annotated[tuple[EntityId, ...], Field(min_length=2)]


def read_yaml(path: Path) -> Any:
    """Read a YAML file. Dates stay text.

    Raises:
        SourceFileError: If the file cannot be parsed or has a repeated key. It names the
            line.
    """
    try:
        import yaml

        from resolvekit.builder.yaml_keys import UniqueKeyLoader
    except ImportError as error:  # pragma: no cover - optional dep
        raise ImportError(
            "The source files of the builder need pyyaml. "
            "Install it with: pip install 'resolvekit[data]'"
        ) from error
    try:
        return yaml.load(path.read_bytes(), Loader=UniqueKeyLoader)
    except yaml.MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        line = f"line {mark.line + 1}" if mark else "the file"
        raise SourceFileError([f"{path.name}: {line}: {error.problem}"]) from error


def _read_json(path: Path) -> Any:
    """Read a JSON file, with the same errors as ``read_yaml``."""
    try:
        json.loads(path.read_bytes())
    except json.JSONDecodeError as error:
        raise SourceFileError(
            [
                f"{path.name}: line {error.lineno}: {error.msg}. JSON takes double "
                "quotes only, and no comments or trailing commas"
            ]
        ) from error
    # The YAML reader also reads JSON, and gives the line of a repeated key.
    return read_yaml(path)


def read_source[M: BaseModel](path: Path, model: type[M]) -> M:
    """Read a YAML or JSON source file into *model*.

    Raises:
        SourceFileError: If the file breaks a rule. It holds every problem found.
    """
    data = _read_json(path) if path.suffix == ".json" else read_yaml(path)
    try:
        return model.model_validate(data)
    except ValidationError as error:
        raise SourceFileError([*validation_problems(path.name, data, error)]) from error


def validation_problems(
    file: str,
    data: Any,
    error: ValidationError,
    *,
    name_place: Callable[[Any, tuple[int | str, ...]], str] | None = None,
) -> Iterator[str]:
    """Write each error on one line, as file, place in the file, and problem.

    Args:
        file: The name to give the file.
        data: What the file holds.
        error: The errors of the model.
        name_place: Writes the place of an error. The keys to it by default.
    """
    name_place = name_place or _keys_to
    places = [one["loc"] for one in error.errors()]
    for one, place in zip(error.errors(), places, strict=True):
        # A sequence with a bad item also counts as too short.
        if any(len(p) > len(place) and p[: len(place)] == place for p in places):
            continue
        yield f"{file}: {name_place(data, place) or 'as a whole'}: {_describe(one)}"


def _keys_to(data: Any, place: tuple[int | str, ...]) -> str:
    """Write the keys that lead to a place. A record in a list goes by its ID."""
    words = []
    for key in place:
        if key == "[key]":  # Pydantic's mark for an error in the key itself.
            break
        if isinstance(data, list):
            data = data[int(key)]
            fields = data if isinstance(data, dict) else {}
            named = fields.get("entity_id") or fields.get("id")
            words.append(str(named or f"item {int(key) + 1}"))
        else:
            fields = data if isinstance(data, dict) else {}
            # Pydantic gives a false key as 0.
            written = next((one for one in fields if one == key), key)
            data = fields.get(written)
            words.append(str(written))
    return ": ".join(words)


def _describe(error: Mapping[str, Any]) -> str:
    """Say what is wrong and, where the general message does not, what to write."""
    value = error["input"]
    match error["type"]:
        case "tuple_type" | "list_type":
            example = value if isinstance(value, str) else "first, second"
            text = f"{value!r} stands where a list belongs. Write [{example}]"
        case "string_type" if isinstance(value, bool | int | float):
            text = f"{value!r} is not text. Put it in quotes"
        case "string_type":
            text = f"{value!r} stands where one text belongs. Write a single value"
        case "dict_type" | "model_type":
            text = f"{value!r} has no keys, and keys with values belong here"
        case "extra_forbidden":
            text = "unknown key. Correct its spelling, or delete it"
        case "missing":
            text = "is missing. Add it"
        case "string_pattern_mismatch":
            text = f"{value!r} does not have the form {error['ctx']['pattern']}"
        case "too_short" if not value:
            text = "is empty. Add an entry or delete the key"
        case "too_short":
            least = error["ctx"]["min_length"]
            text = f"has fewer than {least} entries. Add the others or delete the key"
        case _:
            text = error["msg"].removeprefix("Value error, ")
    return text


def repeated_id_problems(file: str, ids: Iterable[str]) -> list[str]:
    """Report each ID that more than one record of a list has."""
    seen: set[str] = set()
    repeated = dict.fromkeys(one for one in ids if one in seen or seen.add(one))
    return [f"{file}: {one}: is listed twice. Join the two entries" for one in repeated]


def collect_problems(checks: Iterable[Callable[[], object]]) -> list[str]:
    """Run every check, and return the problems of all that raise."""
    problems: list[str] = []
    for check in checks:
        try:
            check()
        except SourceFileError as error:
            problems.extend(error.problems)
    return problems


# Names in the packs


class ListedName(NamedTuple):
    """A name that a source file gives to a record.

    ``place`` is the file and the keys to the name.
    """

    place: str
    entity_id: str
    value: str


@dataclass(frozen=True, slots=True)
class PackNames:
    """The records of some databases, and the records that hold each name."""

    labels: Mapping[str, str]
    types: Mapping[str, str]
    names: Mapping[str, frozenset[tuple[str, str, str]]]
    """The entity ID, language and normalized form of each name, by ``fold_for_match``.

    A query matches a name without its accents, so two such names are the same.
    """

    def describe(self, entity_id: str) -> str:
        return f"{entity_id} ({self.labels.get(entity_id, 'new')})"


def read_pack_names(databases: Iterable[Path]) -> PackNames:
    """Read the records and names of *databases*."""
    labels: dict[str, str] = {}
    types: dict[str, str] = {}
    names: defaultdict[str, set[tuple[str, str, str]]] = defaultdict(set)
    for database in databases:
        with connect_sqlite(database) as db:
            for entity_id, kind, label in db.execute(
                "SELECT entity_id, entity_type, canonical_name FROM entities"
            ):
                labels[entity_id], types[entity_id] = label, kind
            for entity_id, lang, norm in db.execute(
                "SELECT entity_id, lang, value_norm FROM names"
            ):
                names[fold_for_match(norm)].add((entity_id, lang, norm))
    return PackNames(
        labels, types, {key: frozenset(held) for key, held in names.items()}
    )


def shared_name_problems(
    listed: Iterable[ListedName],
    packs: PackNames,
    *,
    file: str,
    shared: Mapping[str, Collection[str]],
    normalizers: Collection[Callable[[str], str]],
    is_rival: Callable[[str, str], bool],
    how_to_undo: Callable[[str], str],
    removed: Collection[tuple[str, str, str]] = (),
) -> list[str]:
    """Report the listed names that another record also has.

    A query for such a name no longer finds one record. The section ``shared_names``
    of a file declares the names that several records do have.

    Args:
        listed: The names that the files add.
        packs: The records and names in the packs.
        file: The file with the section ``shared_names``.
        shared: That section: the entity IDs that share a name, by name.
        normalizers: The ways in which the packs can store a name.
        is_rival: Whether a record, the second argument, may not have a name of the
            first.
        how_to_undo: Says how to take a wrong name from a record in the packs.
        removed: The entity ID, language and normalized form of the names that the files
            take out of the packs.
    """
    listed = list(listed)
    given: defaultdict[str, dict[str, str]] = defaultdict(dict)
    for name in listed:
        for key in _match_keys(name.value, normalizers):
            given[key].setdefault(name.entity_id, name.place)

    def stored(key: str) -> set[str]:
        return {row[0] for row in packs.names.get(key, ()) if row not in removed}

    problems: dict[str, None] = {}
    allowed: defaultdict[str, set[str]] = defaultdict(set)
    for value, sharers in shared.items():
        holders: set[str] = set()
        for key in _match_keys(value, normalizers):
            allowed[key].update(sharers)
            holders |= stored(key) | given[key].keys()
        for one in sharers:
            if one not in holders:
                problems[
                    f"{file}: shared_names: {value}: {one} does not have this name. "
                    "Correct the ID, or delete it here"
                ] = None

    reported: set[tuple[str, str, str]] = set()
    for name in listed:
        for key in sorted(_match_keys(name.value, normalizers)):
            for other in sorted(stored(key) | given[key].keys()):
                if (
                    other == name.entity_id
                    or {name.entity_id, other} <= allowed[key]
                    or (other, name.entity_id, key) in reported
                    or not is_rival(name.entity_id, other)
                ):
                    continue
                reported.add((name.entity_id, other, key))
                if place := given[key].get(other):
                    advice = f", listed in {place!r}. Delete the wrong one"
                else:
                    advice = (
                        ". Delete it here, or, if it is wrong for "
                        f"{other}, {how_to_undo(other)}"
                    )
                problems[
                    f"{name.place}: {name.value!r} is also a name of "
                    f"{packs.describe(other)}{advice}. If both have this name, add it "
                    f"to shared_names in {file}"
                ] = None
    return [*problems]


def _match_keys(value: str, normalizers: Iterable[Callable[[str], str]]) -> set[str]:
    return {fold_for_match(normalize(value)) for normalize in normalizers}
