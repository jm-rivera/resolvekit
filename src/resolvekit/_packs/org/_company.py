"""Which organizations match with a legal form that their names lack."""

from collections.abc import Collection

from resolvekit._core.model import EntityRecord
from resolvekit._core.util.name_words import (
    has_every_word,
    identifying_words,
    legal_forms,
    may_share_legal_form,
)

# A record of the general type "org" may be a company.
COMPANY_TYPES = frozenset({"org", "org.company"})


def may_name(text: str, entity: EntityRecord) -> bool:
    """Tell whether *text* may stand for one of the names of *entity*."""
    names = [name.value for name in entity.names]
    return bool(names_for(text, names, entity.entity_type))


def is_known_by_first_words(entity: EntityRecord) -> bool:
    """Tell whether the first words of a name may stand for the entity.

    That holds for "Samsung" and Samsung Electronics. "Bosch" is a company, and not the
    foundation Bosch Stiftung, which the data lists as one.
    """
    return entity.entity_type in COMPANY_TYPES and not (
        entity.entity_type == "org.company"
        and any(
            "stiftung" in identifying_words(name.value_norm) for name in entity.names
        )
    )


def names_for(text: str, names: Collection[str], entity_type: str) -> list[str]:
    """Return those of an entity's *names* that *text* may stand for.

    "Canon Ltd" may stand for "Canon Inc.", because a company is often written with
    another legal form of its language. "Merck KGaA" is not Merck & Co., Inc., and
    "World Bank Ltd" is not the World Bank. "GIZ GmbH" may stand for "GIZ", because the
    full name of GIZ ends in "GmbH". A name with another legal form must be typed in
    full.
    """
    own = set().union(*map(legal_forms, names))
    if entity_type in COMPANY_TYPES:
        with_form = [name for name in names if legal_forms(name)]
        if with_form and not any(may_share_legal_form(text, one) for one in with_form):
            return []
        return list(names)
    if legal_forms(text) <= own:
        return list(names)
    return [name for name in names if legal_forms(name) and has_every_word(text, name)]
