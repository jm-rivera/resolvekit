"""Codes of places."""

import re
from typing import Final, NamedTuple

from resolvekit._core.engine import CodeOwner, CodeQuery
from resolvekit._core.store import EntityStore
from resolvekit._core.util.iso_codes import FORMER_ISO3
from resolvekit._packs.geo.short_input import short_input_blocked
from resolvekit._shared.codes import identifier_owners

# Code system of the International Olympic Committee.
OLYMPIC_SYSTEM: Final = "ioccountrycode"


class _Shape(NamedTuple):
    """A code system, and the shape of its codes in lower case."""

    system: str
    pattern: re.Pattern[str]


# The first system with an owner of the code decides.
_SHAPES: Final = (
    _Shape("dcid", re.compile(r".*/.*", re.DOTALL)),
    _Shape("wikidata", re.compile(r"(?:wikidata:)?q\d+")),
    _Shape("iso2", re.compile(r"[a-z]{2}")),
    _Shape("iso3", re.compile(r"[a-z]{3}")),
    _Shape("iso_numeric", re.compile(r"\d{3}")),
    _Shape("iso3166_2", re.compile(r"[a-z]{2}-[a-z0-9]{1,3}")),
)


# Code systems of the texts for which no shape finds an owner. These hold structured
# identifiers (ISO / IOC / ITU / UN M49 / GS1 / UIC / WIPO / dcid / wikidata)
# whose values never collide with ordinary name queries.
#
# FIPS 10-4 is left out, because its two letters are read as an ISO code or an
# abbreviation: "SW" would be Sweden and "WA" Namibia. Its codes match with
# from_system="fips104". An Olympic code that others use for another place needs
# from_system= too: see _is_code_of_another_place().
#
# The geo store also carries catalogue cross-reference IDs (viafId, gndId,
# whosOnFirstId, quoraTopicId, swedishNationalEncyclopediaId) with word-like
# values. swedishNationalEncyclopediaId "georgia" is on the US state geoId/13, and
# matching it would hide the name of country/GEO.
# Apart from FIPS, keep this set in sync with the resolution-worthy systems in
# builder/sources/datacommons/geo/mappings.py.
_OTHER_SYSTEMS: Final = frozenset(
    {
        "dcid",
        "wikidata",
        "iso2",
        "iso3",
        "iso_numeric",
        "iso3166_2",
        "geonames",
        "undata",
        "undata:coo",
        "undata:counterpart",
        OLYMPIC_SYSTEM,
        "itulettercode",
        "gs1countrycode",
        "uicnumericalcountrycode",
        "uicalphabeticalcountrycode",
        "wipost3id",
    }
)


def find_codes(asked: CodeQuery) -> list[CodeOwner]:
    """Return the places that have the text as a code.

    The first system in ``_SHAPES`` that owns the code decides. If a filter rejects
    its owners, no other system reassigns the code.
    """
    raw, key, store = asked.query.raw_text, asked.key, asked.store
    if short_input_blocked(raw, key, asked.context):
        return []
    for system, pattern in _SHAPES:
        if not pattern.fullmatch(key):
            continue
        for value in _stored_forms(system, raw, key):
            if owners := store.lookup_code(system, value):
                return [CodeOwner(entity_id, system) for entity_id in owners]
    owners = [
        CodeOwner(entity_id, system)
        for entity_id, system in store.lookup_code_any(key)
        if system in _OTHER_SYSTEMS
    ]
    if _is_code_of_another_place(key, store):
        added = store.lookup_user_code(OLYMPIC_SYSTEM, key)
        kept = [
            owner
            for owner in owners
            if owner.system != OLYMPIC_SYSTEM or owner.entity_id in added
        ]
        if not kept:
            asked.say(
                f"{raw.strip()!r} is an Olympic code that others use for another "
                f"place, so it needs from_system={OLYMPIC_SYSTEM!r}."
            )
        owners = kept
    return owners or identifier_owners(asked)


def _stored_forms(system: str, raw: str, key: str) -> tuple[str, ...]:
    """Return the forms in which the data can have a code."""
    if system == "dcid":
        return raw, key
    if system == "wikidata":
        item = key.removeprefix("wikidata:")
        return item, item[1:]
    if system == "iso_numeric":
        # The data has no zeros in front.
        return key, key.lstrip("0") or "0"
    if system == "iso3166_2":
        return key, key.upper()
    return (key,)


def _is_code_of_another_place(key: str, store: EntityStore) -> bool:
    """Whether an Olympic code is also a code that others use for another place.

    "BUR" is Burkina Faso's Olympic code and was Burma's ISO code. "CHI" is Chile's,
    and the World Bank's code for the Channel Islands. ISO codes in force keep their
    meaning.
    """
    if not store.lookup_code(OLYMPIC_SYSTEM, key) or store.lookup_code("iso3", key):
        return False
    code = key.upper()
    if code in FORMER_ISO3:
        return True
    # Most texts do not get here, so they do not load the group files.
    from resolvekit._core.groups import shipped_groups

    return shipped_groups().own_line(code) is not None
