"""Names of national agencies and parties that many countries give to one of their own.

The OECD's lists have one "Ministry of Commerce", that of Thailand, and the parties
are of the United States and Puerto Rico. The name alone does not say which country is
meant.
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
        country: frozenset(map(text_key, names))
        for country, names in data["needs_country"].items()
    }


def needs_country(country: str, name: str) -> bool:
    """Tell whether *name*, of a body of *country*, is the name of others elsewhere."""
    return text_key(name) in _load_names().get(country, ())
