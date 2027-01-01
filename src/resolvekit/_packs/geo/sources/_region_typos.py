"""Corrections that would give a place in another region."""

from resolvekit._core.util.normalization import match_text

# A region of this many letters or fewer is an abbreviation. One or two edits turn it
# into that of another region.
_ABBREVIATION_MAX_LENGTH = 3


def changes_region(text_norm: str, corrected: str) -> bool:
    """Tell whether a correction changes the abbreviation after the last comma.

    "Rainbow, AB" is not a misspelt "Rainbow, CA". The text can lack the comma.
    """
    _, comma, last_part = corrected.rpartition(",")
    region = match_text(last_part)
    return (
        bool(comma)
        and 0 < len(region) <= _ABBREVIATION_MAX_LENGTH
        and not f" {match_text(text_norm)}".endswith(f" {region}")
    )
