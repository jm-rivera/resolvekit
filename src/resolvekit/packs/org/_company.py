"""Which organizations match with a legal form that their names lack."""

from collections.abc import Collection

from resolvekit.core.util.name_words import legal_form

# A record of the general type "org" may be a company.
COMPANY_TYPES = frozenset({"org", "org.company"})


def names_for(text: str, names: Collection[str], entity_type: str) -> list[str]:
    """Return those of an entity's *names* that *text* may stand for.

    "Canon Ltd" may stand for "Canon", because a company is often written with
    another legal form. "World Bank Ltd" is not the World Bank. "GIZ GmbH" may stand
    for "GIZ", because the full name of GIZ ends in "GmbH".
    """
    form = legal_form(text)
    if entity_type in COMPANY_TYPES or form in {"", *map(legal_form, names)}:
        return list(names)
    return [name for name in names if legal_form(name)]
