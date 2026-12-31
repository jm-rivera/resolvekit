"""Names of national agencies that many countries give to a body of their own.

The OECD's lists have one "Ministry of Commerce", that of Thailand. The name alone does
not say which country is meant.
"""

import json
from functools import cache
from importlib.resources import files

from resolvekit._shared.sources.other_meanings import text_key


@cache
def _load_names() -> dict[str, frozenset[str]]:
    data = json.loads(
        files("resolvekit._packs.org")
        .joinpath("data/national_names.json")
        .read_text(encoding="utf-8")
    )
    return {
        donor: frozenset(map(text_key, names))
        for donor, names in data["needs_country"].items()
    }


def needs_country(donor: str, name: str) -> bool:
    """Tell whether *name*, of an agency of *donor*, is the name of others elsewhere."""
    return text_key(name) in _load_names().get(donor, ())
