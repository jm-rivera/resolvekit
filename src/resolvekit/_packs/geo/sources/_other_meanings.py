"""The shared list of texts with another meaning, applied to places."""

from functools import partial

from resolvekit._packs._places import _SMALL_ENTITY_TYPE_PREFIXES
from resolvekit._shared.sources.other_meanings import without_other_meanings

# A listed text is no country or region even as part of a name: "seven" is not the G7.
# A town may have it as part of its name.
without_other_places = partial(
    without_other_meanings, never=_SMALL_ENTITY_TYPE_PREFIXES
)
