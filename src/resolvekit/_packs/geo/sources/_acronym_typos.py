"""The shared rule on misspelt acronyms, applied to groups of countries and bodies."""

from functools import partial

from resolvekit._packs._places import GROUP_TYPES
from resolvekit._shared.sources.acronym_typos import without_acronym_typos

# An abbreviation of a country, such as "USSR", is still corrected.
without_group_acronym_typos = partial(without_acronym_typos, entity_types=GROUP_TYPES)
