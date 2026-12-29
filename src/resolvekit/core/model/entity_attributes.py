"""Pure helpers for EntityRecord attribute access and pivot dispatch.

``read_output`` reads one output: a code, an attribute, a computed property or a
name (``name:<lang|kind>[:<script>]``). ``dispatch_pivot`` adds the rule of
``EntityRecord.to()`` for a missing value. ``core.api.output_spec`` adds fallback
chains and the ``on_no_value`` policy of an output.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Literal

from resolvekit.core.errors import UnknownCodeSystemError
from resolvekit.core.model.name_grammar import apply_name, parse_name_grammar

if TYPE_CHECKING:
    from resolvekit.core.model.entity import EntityRecord

KNOWN_PIVOTS: frozenset[str] = frozenset(
    {"name", "flag", "continent", "iso2", "iso3", "numeric", "aliases"}
)

# Outputs worked out from a code. A code or attribute of the same name in the loaded
# data replaces them.
DERIVED_OUTPUTS: frozenset[str] = frozenset({"flag", "numeric"})

# Outputs that are read from the stored code or attribute of the same name.
_PIVOTS_FROM_CODES = frozenset({"iso2", "iso3"})
_PIVOTS_FROM_ATTRIBUTES = frozenset({"continent"})

# Code systems in the bundled datapacks. No bundled attribute shares one of
# these names, so pivoting to one returns a code string or None.
type _BundledCodeSystem = Literal[
    "archinformlocationid",
    "babelnetid",
    "bbcthingsid",
    "czechnkcrautid",
    "dcid",
    "encyclopediabritannicaonlineid",
    "encyclopediauniversalisid",
    "facebookid",
    "fastid",
    "fec:party",
    "figi:share_class",
    "finlandysoid",
    "fips104",
    "franceidrefid",
    "francenationallibraryid",
    "gacsid",
    "gettythesaurusofgeographicnamesid",
    "gndid",
    "greatrussianencyclopediaonlineid",
    "gs1countrycode",
    "hdsid",
    "ioccountrycode",
    "iso2",
    "iso3",
    "iso3166_2",
    "iso_numeric",
    "israelnationallibraryid",
    "ituisoiecobjectid",
    "itulettercode",
    "japangeonlpid",
    "lemondediplomatiquesubjectid",
    "libraryofcongressauthorityid",
    "m49",
    "musicbrainzareaid",
    "nationaldietlibraryid",
    "norwaysnlid",
    "oecd:agency",
    "oecd:channel",
    "oecd:dotstat",
    "oecd:provider",
    "oecd:recipient",
    "osmrelationid",
    "quoratopicid",
    "sec:cik",
    "statoidsid",
    "stwthesaurusforeconomicsid",
    "swedishnationalencyclopediaid",
    "uicalphabeticalcountrycode",
    "uicnumericalcountrycode",
    "undata",
    "undata:coo",
    "undata:counterpart",
    "unescothesaurusid",
    "unitedkingdomparliamentthesaurusid",
    "unitedstatesnationalarchivesidentifier",
    "viafid",
    "wb:ids:counterpart",
    "whosonfirstid",
    "wikidata",
    "wipost3id",
    "worldcatidentitiesid",
]

_REGIONAL_INDICATOR_BASE = 0x1F1E6  # ord('🇦')
_ASCII_UPPER_BASE = ord("A")


def _flag_from_iso2(iso2: str) -> str:
    """Return the flag emoji for a two-letter ISO 3166-1 alpha-2 code.

    Args:
        iso2: Two-letter ISO 3166-1 alpha-2 country code (e.g. ``"US"``).

    Returns:
        A two-character string of Unicode regional indicator symbols,
        e.g. ``"🇺🇸"`` for ``"US"``.

    Raises:
        ValueError: If ``iso2`` is not exactly two ASCII uppercase letters.
    """
    if len(iso2) != 2 or not iso2.isalpha():
        raise ValueError(f"iso2 must be a two-letter code, got {iso2!r}")
    return "".join(
        chr(_REGIONAL_INDICATOR_BASE + (ord(ch.upper()) - _ASCII_UPPER_BASE))
        for ch in iso2
    )


def read_output(
    entity: EntityRecord,
    target: str | type[EntityRecord],
) -> object | None:
    """Return the value of one output for *entity*, or ``None`` when it has none.

    Routing order:
    1. ``target is EntityRecord`` returns the entity itself.
    2. A name in ``KNOWN_PIVOTS`` returns ``getattr(entity, target)``. Bare
       ``"name"`` returns ``entity.canonical_name``. For ``DERIVED_OUTPUTS`` the
       stored code or attribute comes first.
    3. ``target.startswith("name:")`` returns the name that the grammar token
       selects.
    4. Any other name returns what :func:`read_stored` finds.

    Raises:
        UnknownOutputError: When ``target`` is a malformed name-grammar token.
        TypeError: When ``target`` is a list or other unsupported type.
    """
    from resolvekit.core.model.entity import EntityRecord as _EntityRecord

    if target is _EntityRecord:
        return entity
    if not isinstance(target, str):
        raise _invalid_pivot_type(target)
    if (
        target in DERIVED_OUTPUTS
        and (stored := read_stored(entity, target)) is not None
    ):
        return stored
    if target in KNOWN_PIVOTS:
        return getattr(entity, target)
    if target.startswith("name:"):
        return apply_name(entity, parse_name_grammar(target))
    return read_stored(entity, target)


def read_stored(entity: EntityRecord, name: str) -> object | None:
    """Return the code of this name, else the attribute, else ``None``."""
    if (code := entity.codes_dict.get(name)) is not None:
        return code
    return entity.attributes.get(name)


def is_fixed_output(target: str) -> bool:
    """Return whether *target* is an output of every entity, whatever is loaded."""
    return target in KNOWN_PIVOTS or target.startswith("name:")


def hidden_outputs(
    *, codes: Iterable[str] = (), attributes: Iterable[str] = ()
) -> list[str]:
    """Return the stored names that ``to=`` cannot read, in sorted order.

    :func:`read_output` reads a fixed output first, so a stored code or attribute
    of the same name is hidden, unless the output is read from it or gives way to it.
    ``numeric`` is refused as a code, because ``entity(numeric=...)`` and
    ``context=`` read the ISO numeric code.
    """
    hidden = {
        name
        for name in codes
        if is_fixed_output(name) and name not in _PIVOTS_FROM_CODES | {"flag"}
    }
    hidden.update(
        name
        for name in attributes
        if is_fixed_output(name)
        and name not in _PIVOTS_FROM_ATTRIBUTES | DERIVED_OUTPUTS
    )
    return sorted(hidden)


def dispatch_pivot(
    entity: EntityRecord,
    target: str | type[EntityRecord],
) -> object:
    """Return one output of *entity* without knowing what else is loaded.

    Reads the value with :func:`read_output`. A fixed output that the entity
    lacks gives ``None``. Any other name that it lacks raises, because the entity
    alone cannot show that the name exists elsewhere.

    Args:
        entity: The resolved ``EntityRecord``.
        target: A known pivot name, code system name, attribute key,
            name-grammar token (e.g. ``"name:fr"``), or ``EntityRecord`` type.

    Returns:
        The requested value, or the entity itself when ``target is EntityRecord``.

    Raises:
        UnknownOutputError: When ``target`` is a malformed name-grammar token.
        UnknownCodeSystemError: When the entity has no such code or attribute.
        TypeError: When ``target`` is a list or other unsupported type.
    """
    value = read_output(entity, target)
    if value is None and isinstance(target, str) and not is_fixed_output(target):
        raise UnknownCodeSystemError(
            target, sorted({*entity.codes_dict, *KNOWN_PIVOTS})
        )
    return value


def _invalid_pivot_type(target: object) -> TypeError:
    if isinstance(target, list):
        err = TypeError(
            "to= takes a single target string; "
            "for a fallback chain like ['iso3', 'name'] "
            "use rk.to([...])"
        )
        setattr(err, "hint", "use rk.to([...]) for chains")  # noqa: B010
        return err

    return TypeError(
        f"to= must be str, EntityRecord, or None; got {type(target).__name__}"
    )


def validate_pivot_target(target: object) -> None:
    """Validate explicit pivot syntax without assuming a catalogue's attributes."""
    from resolvekit.core.model.entity import EntityRecord
    from resolvekit.core.model.name_grammar import parse_name_grammar

    if isinstance(target, str):
        if target.startswith("name:"):
            parse_name_grammar(target)
    elif target is not EntityRecord:
        raise _invalid_pivot_type(target)
