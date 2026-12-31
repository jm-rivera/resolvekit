"""Entity record models returned by stores."""

from __future__ import annotations

import contextlib
import copy
import functools
import json
import marshal
from collections.abc import Callable, Iterable, Sequence
from datetime import date
from sys import intern
from typing import TYPE_CHECKING, Any, Self, override

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_core import PydanticSerializationError

# The slots of a model, read and set without the checks of a frozen one.
_SLOTS = BaseModel.__dict__
_get_values = _SLOTS["__dict__"].__get__
_set_values = _SLOTS["__dict__"].__set__
_set_field_names = _SLOTS["__pydantic_fields_set__"].__set__
_set_extra = _SLOTS["__pydantic_extra__"].__set__
_set_private = _SLOTS["__pydantic_private__"].__set__


class _Record(BaseModel):
    """A frozen model that the store can build from values it has checked."""

    model_config = ConfigDict(frozen=True)

    @classmethod
    def _of(cls, values: dict[str, Any]) -> Self:
        """Return a record of *values*, which must be valid and in field order.

        All such records of a class hold one set of field names.
        """
        record = object.__new__(cls)
        _set_values(record, values)
        _set_field_names(record, _field_names(cls))
        _set_extra(record, None)
        _set_private(record, None)
        return record

    @property
    @override
    def model_fields_set(self) -> set[str]:
        """The names of the fields that were set when the record was made."""
        names = self.__pydantic_fields_set__
        if names is _field_names(type(self)):
            # The caller may change this set, so it must belong to this record.
            names = names.copy()
            _set_field_names(self, names)
        return names


@functools.cache
def _field_names(cls: type[BaseModel]) -> set[str]:
    return set(cls.model_fields)


class NameRecord(_Record):
    """A name/alias for an entity.

    Attributes:
        value: Original name text
        value_norm: Normalized form for matching
        kind: Name type (e.g., "canonical", "alias", "endonym", "exonym", "abbr", "acronym").
            A name of the kind "whole", such as a formal or former name, matches only
            as a whole.
        lang: Language code, optionally with region, script or variant subtags
        script: ISO 15924 script code
        is_preferred: Whether this is a preferred name for display
    """

    value: str = Field(..., min_length=1)
    value_norm: str = Field(..., min_length=1)
    kind: str = Field(..., min_length=1)
    lang: str | None = Field(
        default=None,
        max_length=63,
        pattern=r"^(?:.{0,3}|[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})+)$",
    )
    script: str | None = Field(default=None, max_length=4)
    is_preferred: bool = Field(default=False)


class CodeRecord(_Record):
    """A code identifier for an entity.

    Attributes:
        system: Code system (e.g., "iso3166-1", "wikidata", "dcid")
        value: Original code value
        value_norm: Normalized code value for matching
    """

    system: str = Field(..., min_length=1)
    value: str = Field(..., min_length=1)
    value_norm: str = Field(..., min_length=1)


class RelationRecord(_Record):
    """A relation to another entity.

    Attributes:
        relation_type: Type of relation (e.g., "contained_in", "member_of",
            "subsidiary_of", "succeeded_by")
        target_id: Entity ID of the related entity
        valid_from: ISO-8601 date string when this relation became valid
            (None = always valid from the start). Compared lexicographically;
            ISO-8601 string ordering equals chronological ordering.
        valid_until: ISO-8601 date string when this relation expired
            (None = no expiry). Half-open right: a relation with
            ``valid_until="2020-02-01"`` is active for ``as_of <= "2020-01-31"``
            and inactive from ``as_of >= "2020-02-01"``.
    """

    relation_type: str = Field(..., min_length=1)
    target_id: str = Field(..., min_length=1)
    valid_from: str | None = Field(default=None)
    valid_until: str | None = Field(default=None)


type _Rows = Sequence[tuple[Any, ...]]

_HEAD = ("entity_id", "entity_type", "canonical_name", "canonical_name_norm")
# The fields that a stored record builds on first use.
_PARTS = (
    "names",
    "codes",
    "relations",
    "valid_from",
    "valid_until",
    "attributes",
    "prominence",
    "country_code",
)
_UNREAD = "_unread"
_ATTRIBUTE_TYPES = {str, int, float, bool}


class EntityRecord(_Record):
    """Domain-neutral entity record returned by stores.

    This is the core entity representation used throughout the system.
    Domain packs may wrap this with additional domain-specific fields.

    Attributes:
        entity_id: Unique identifier (e.g., DCID)
        entity_type: Type string (e.g., "geo.country", "org.institution")
        canonical_name: Primary display name
        canonical_name_norm: Normalized canonical name for matching
        names: Alternative names/aliases
        codes: Code identifiers (ISO, Wikidata, etc.)
        relations: Relations to other entities
        valid_from: Start of validity period
        valid_until: End of validity period (None = still valid)
        attributes: The user's own attribute columns, and those of resolvekit's
            data that are meant for users, such as ``centroid_lat``
        prominence: Weight from 0 to 1 that ranks entities with the same name. Only
            resolvekit's own data sets it.
        country_code: ISO 3166-1 alpha-2 code of the country that the entity is in,
            or a subdivision code that starts with it. For a company, the country
            that it is registered in. Only resolvekit's own data sets it.
    """

    entity_id: str = Field(..., min_length=1)
    entity_type: str = Field(..., min_length=1)
    canonical_name: str = Field(..., min_length=1)
    canonical_name_norm: str = Field(..., min_length=1)
    names: list[NameRecord] = Field(default_factory=list)
    codes: list[CodeRecord] = Field(default_factory=list)
    relations: list[RelationRecord] = Field(default_factory=list)
    valid_from: date | None = Field(default=None)
    valid_until: date | None = Field(default=None)
    attributes: dict[str, str | int | float | bool] = Field(default_factory=dict)
    prominence: float | None = Field(default=None)
    country_code: str | None = Field(default=None)

    def _detached(self) -> EntityRecord:
        """Return a record whose mutable containers belong to the caller."""
        # The model and its child records are frozen, but their containers
        # are mutable. A caller may edit a returned list without owning the LRU.
        values = _get_values(self).copy()
        own = {
            field: value.copy()
            for field, value in values.items()
            if isinstance(value, (list, dict))
        }
        if _UNREAD in values:
            return EntityRecord._of(values | own)
        return self.model_copy(update=own)

    def _lent(self) -> EntityRecord:
        """Return a record that copies its parts from this one on first use.

        A part is built once, here, for all records lent. The caller must keep this
        record to itself, because a change to it would show in those lent.
        """
        return EntityRecord._with_unread(
            {
                "entity_id": self.entity_id,
                "entity_type": self.entity_type,
                "canonical_name": self.canonical_name,
                "canonical_name_norm": self.canonical_name_norm,
                _UNREAD: self,
            }
        )

    @classmethod
    def _with_unread(cls, values: dict[str, Any]) -> Self:
        """Return a record of the head fields and of the parts still to build."""
        record = cls._of(values)
        if not _pydantic_reads_parts():
            record._read_all()
        return record

    @classmethod
    def _from_rows(
        cls,
        entity: Sequence[Any],
        *,
        names: _Rows,
        codes: _Rows,
        relations: _Rows,
        attributes: str | None,
        prominence: float | None = None,
        country_code: str | None = None,
    ) -> EntityRecord:
        """Return the record of one entity from its rows, with values in field order.

        *entity* holds the scalar fields. Invalid rows raise here. The parts of a
        valid record stay packed until they are used, which takes a fraction of the
        memory and leaves the garbage collector one object to visit.

        Raises:
            ValidationError: A value is invalid.
        """
        loaded = _load_attributes(attributes)
        entity_id, entity_type, name, name_norm, valid_from, valid_until = entity
        if (
            valid_from is valid_until is None
            and type(entity_id) is type(entity_type) is str
            and type(name) is type(name_norm) is str
            and entity_id
            and entity_type
            and name
            and name_norm
            and _are_plain_rows(names, codes, relations)
            and _are_plain_attributes(loaded, attributes)
        ):
            return cls._with_unread(
                {
                    "entity_id": entity_id,
                    "entity_type": intern(entity_type),
                    "canonical_name": name,
                    "canonical_name_norm": name if name == name_norm else name_norm,
                    _UNREAD: marshal.dumps(
                        (
                            names,
                            codes,
                            relations,
                            attributes if loaded else None,
                            prominence,
                            country_code,
                        )
                    ),
                }
            )
        return cls.model_validate(
            {
                "entity_id": entity_id,
                "entity_type": entity_type,
                "canonical_name": name,
                "canonical_name_norm": name_norm,
                "names": _as_dicts(
                    NameRecord, [(*row[:-1], bool(row[-1])) for row in names]
                ),
                "codes": _as_dicts(CodeRecord, codes),
                "relations": _as_dicts(RelationRecord, relations),
                "valid_from": valid_from,
                "valid_until": valid_until,
                "attributes": loaded,
                "prominence": prominence,
                "country_code": country_code,
            }
        )

    def _read_parts(self, wanted: Iterable[str]) -> dict[str, Any]:
        """Build the *wanted* parts, and return the dict that holds the values.

        Threads that build a part at the same time all keep the first one stored.
        """
        values = _get_values(self)
        unread = values.get(_UNREAD)
        missing = [part for part in wanted if part not in values]
        if unread is None or not missing:
            return values
        if isinstance(unread, EntityRecord):
            lender = unread._read_parts(missing)
            for part in missing:
                value = lender[part]
                if isinstance(value, (list, dict)):
                    value = value.copy()
                values.setdefault(part, value)
            return values
        names, codes, relations, attributes, prominence, country_code = marshal.loads(
            unread
        )
        for part in missing:
            value = None
            if part == "names":
                value = [_name(*row) for row in names]
            elif part == "codes":
                value = [_code(*row) for row in codes]
            elif part == "relations":
                value = [_relation(*row) for row in relations]
            elif part == "attributes":
                loaded = json.loads(attributes) if attributes else {}
                value = {intern(key): item for key, item in loaded.items()}
            elif part == "prominence":
                value = prominence
            elif part == "country_code":
                value = country_code
            values.setdefault(part, value)
        return values

    def _read_all(self) -> dict[str, Any]:
        values = _get_values(self)
        if _UNREAD not in values:
            return values
        self._read_parts(_PARTS)
        whole = {field: values[field] for field in (*_HEAD, *_PARTS)}
        _set_values(self, whole)
        return whole

    # Pydantic compares, copies, prints, pickles and serializes a record through its
    # ``__dict__``, so reading that builds every part.
    __dict__ = property(_read_all, _set_values)

    if not TYPE_CHECKING:

        def __getattr__(self, name: str) -> object:
            if name in _PARTS:
                values = self._read_parts((name,))
                if name in values:
                    return values[name]
            return super().__getattr__(name)

    @property
    def codes_dict(self) -> dict[str, str]:
        """All code records as a ``{system: value}`` mapping.

        When a system appears more than once, the first occurrence wins.
        ``iso_numeric`` values are zero-padded to the canonical 3-digit form.
        """
        result: dict[str, str] = {}
        for cr in self.codes:
            value = cr.value.zfill(3) if cr.system == "iso_numeric" else cr.value
            result.setdefault(cr.system, value)
        return result

    @property
    def iso2(self) -> str | None:
        """ISO 3166-1 alpha-2 code, or ``None`` if not available."""
        return self.codes_dict.get("iso2")

    @property
    def iso3(self) -> str | None:
        """ISO 3166-1 alpha-3 code, or ``None`` if not available."""
        return self.codes_dict.get("iso3")

    @property
    def numeric(self) -> str | None:
        """ISO 3166-1 numeric code, zero-padded to 3 digits, or ``None`` if not available."""
        return self.codes_dict.get("iso_numeric")

    @property
    def name(self) -> str:
        """Primary display name (``canonical_name``)."""
        return self.canonical_name

    @property
    def flag(self) -> str | None:
        """Flag emoji derived from the ISO 3166-1 alpha-2 code, or ``None``."""
        from resolvekit._core.model.entity_attributes import _flag_from_iso2

        iso2 = self.iso2
        if iso2 is None:
            return None
        try:
            return _flag_from_iso2(iso2)
        except ValueError:
            return None

    @property
    def continent(self) -> str | None:
        """Continent name from ``attributes``, or ``None`` if not set."""
        val = self.attributes.get("continent")
        return str(val) if val is not None else None

    @property
    def aliases(self) -> list[str]:
        """All non-canonical name values, deduplicated and in declaration order.

        Excludes the canonical name and any duplicate values.
        """
        seen: set[str] = {self.canonical_name}
        result: list[str] = []
        for nr in self.names:
            if nr.value in seen:
                continue
            seen.add(nr.value)
            result.append(nr.value)
        return result

    def code(self, system: str) -> str | None:
        """Return the code value for *system*, or ``None`` if absent.

        Args:
            system: Code system name, e.g. ``"iso3"`` or ``"wikidata"``.
        """
        return self.codes_dict.get(system)

    def attribute(self, key: str, default: object = None) -> object:
        """Return an entity attribute by key, with an optional default.

        Args:
            key: Attribute name.
            default: Value returned when the key is absent (default ``None``).
        """
        return self.attributes.get(key, default)

    def to(self, system: str) -> object:
        """Pivot this entity to a specific code system or computed property.

        Args:
            system: Target pivot, which is a known computed property (``"iso2"``,
                ``"iso3"``, ``"name"``, ``"flag"``, ``"continent"``,
                ``"numeric"``, ``"aliases"``), a loaded code-system name
                (e.g. ``"wikidata"``), or an attribute key. A stored code or
                attribute called ``flag`` or ``numeric`` comes before the
                computed one. Without one, the entity gives the computed value,
                also when other loaded entities have their own.

        Raises:
            UnknownCodeSystemError: When *system* doesn't match any routing branch.
        """
        from resolvekit._core.model.entity_attributes import dispatch_pivot

        return dispatch_pivot(self, system)

    def __repr__(self) -> str:
        lists = ("names", "codes", "relations")
        counts = "".join(f", {name}={len(getattr(self, name))}" for name in lists)
        return (
            f"EntityRecord(entity_id={self.entity_id!r}, "
            f"entity_type={self.entity_type!r}, "
            f"canonical_name={self.canonical_name!r}{counts})"
        )

    __str__ = __repr__

    def _repr_html_(self) -> str:
        """Jupyter-friendly HTML rendering with scoped CSS.

        Each call gets a unique container ID (``rk-entity-N``) so that the
        styles of one cell do not affect another. All user-supplied strings are
        HTML-escaped.
        """
        # Imported here so that only notebook callers load _repr.
        from resolvekit._core.model._repr import escape, scoped_table

        iso2 = self.iso2 or ""
        flag = self.flag or ""
        iso3 = self.iso3 or ""
        numeric = self.numeric or ""
        continent = self.continent or ""
        aliases_str = ", ".join(self.aliases) if self.aliases else ""

        rows: list[tuple[str, str]] = [
            ("entity_id", self.entity_id),
            ("type", self.entity_type),
            ("name", self.canonical_name),
        ]
        if iso2:
            rows.append(("iso2", iso2))
        if iso3:
            rows.append(("iso3", iso3))
        if flag:
            rows.append(("flag", flag))
        if numeric:
            rows.append(("numeric", numeric))
        if continent:
            rows.append(("continent", continent))
        if aliases_str:
            rows.append(("aliases", aliases_str))
        for key, val in self.codes_dict.items():
            if key not in {"iso2", "iso3", "iso_numeric"}:
                rows.append((key, val))

        table_rows = "".join(
            f"<tr><th>{escape(k)}</th><td>{escape(v)}</td></tr>" for k, v in rows
        )
        return scoped_table(
            prefix="rk-entity", rows_html=table_rows, css_class="rk-entity"
        )


@functools.cache
def _pydantic_reads_parts() -> bool:
    """Return whether the installed pydantic builds the parts of a record it uses.

    It does while it reads ``__dict__`` as an attribute, which it does not promise.
    If a version stops doing so, records are built in full when they are read.
    """
    uses: tuple[Callable[[EntityRecord], object], ...] = (
        lambda record: record.model_dump(warnings=False),
        lambda record: record == whole,
        EntityRecord.__getstate__,
        copy.copy,
        BaseModel.__repr__,
    )
    head = dict.fromkeys(_HEAD, "x")
    whole = EntityRecord.model_validate(head)
    for use in uses:
        record = EntityRecord._of(
            {**head, _UNREAD: marshal.dumps(((), (), (), None, None, None))}
        )
        with contextlib.suppress(PydanticSerializationError):
            use(record)
        if _UNREAD in _get_values(record):
            return False
    return True


# Pydantic checks each label once. A bounded cache holds the few there are.
@functools.lru_cache(maxsize=1024)
def _are_name_labels(kind: object, lang: object, script: object) -> bool:
    try:
        name = NameRecord.model_validate(
            {
                "value": "x",
                "value_norm": "x",
                "kind": kind,
                "lang": lang,
                "script": script,
            }
        )
    except ValidationError:
        return False
    return (name.kind, name.lang, name.script) == (kind, lang, script)


def _are_plain_rows(names: _Rows, codes: _Rows, relations: _Rows) -> bool:
    """Return whether pydantic would accept the rows and keep each value as it is."""
    for value, value_norm, kind, lang, script, _ in names:
        if not (
            type(value) is type(value_norm) is str
            and value
            and value_norm
            and _are_name_labels(kind, lang, script)
        ):
            return False
    for system, value, value_norm in codes:
        if not (
            type(system) is type(value) is type(value_norm) is str
            and system
            and value
            and value_norm
        ):
            return False
    for relation_type, target_id, start, end in relations:
        if not (
            type(relation_type) is type(target_id) is str
            and relation_type
            and target_id
            and (start is None or type(start) is str)
            and (end is None or type(end) is str)
        ):
            return False
    return True


_read_json = json.JSONDecoder().raw_decode


def _load_attributes(text: Any) -> Any:
    if not text:
        return {}
    if type(text) is str:
        # Skips the search for white space, half the work of json.loads().
        with contextlib.suppress(json.JSONDecodeError):
            loaded, end = _read_json(text)
            if end == len(text):
                return loaded
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def plain_attributes(text: str | None) -> dict[str, str | int | float | bool] | None:
    """Return the attributes in a row, or None if only a full record can read them."""
    loaded = _load_attributes(text)
    return loaded if _are_plain_attributes(loaded, text) else None


def _are_plain_attributes(loaded: object, text: object) -> bool:
    if not loaded and type(loaded) is dict:
        return True
    return (
        type(loaded) is dict
        and type(text) is str
        and _ATTRIBUTE_TYPES.issuperset(map(type, loaded.values()))
        # Versions of pydantic differ on half of a surrogate pair, which only an
        # escape can hold.
        and "\\ud" not in text
        and "\\uD" not in text
    )


def _as_dicts(cls: type[_Record], rows: _Rows) -> list[dict[str, Any]]:
    return [dict(zip(cls.model_fields, row, strict=True)) for row in rows]


def _name(
    value: str,
    value_norm: str,
    kind: str,
    lang: str | None,
    script: str | None,
    is_preferred: object,
) -> NameRecord:
    return NameRecord._of(
        {
            "value": value,
            "value_norm": value if value == value_norm else value_norm,
            "kind": intern(kind),
            "lang": lang and intern(lang),
            "script": script and intern(script),
            "is_preferred": bool(is_preferred),
        }
    )


def _code(system: str, value: str, value_norm: str) -> CodeRecord:
    return CodeRecord._of(
        {
            "system": intern(system),
            "value": value,
            "value_norm": value if value == value_norm else value_norm,
        }
    )


def _relation(
    relation_type: str, target_id: str, start: str | None, end: str | None
) -> RelationRecord:
    return RelationRecord._of(
        {
            "relation_type": intern(relation_type),
            "target_id": intern(target_id),
            "valid_from": start,
            "valid_until": end,
        }
    )
