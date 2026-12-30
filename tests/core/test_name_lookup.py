"""Which corrections count as replacing the name of another entity."""

import pytest

from resolvekit._core.engine.name_lookup import without_replaced_names
from tests.conftest import MockEntityStore


@pytest.mark.parametrize(
    ("known", "typed", "corrected", "replaced"),
    [
        ("niue", "republic of (niue).", "republic of niger", True),
        ("niue", 'republic of "niue"', "republic of niger", True),
        ("niue", "republic-of-niue", "republic of niger", True),
        ("niue", "republic of/niue,", "republic of niger", True),
        ("north sudan", "republic of north sudan", "republic of south sudan", True),
        ("north sudan", "republic of (north) sudan", "republic of south sudan", True),
        ("guinea-bissau", "guinea bissau town", "guinea bassos town", True),
        ("guinea bissau", "guinea-bissau town", "guinea bassos town", True),
        (
            "cote d'or",
            "state of cote d\N{RIGHT SINGLE QUOTATION MARK}or",
            "state of cote d'azur",
            True,
        ),
        (
            "cote d\N{RIGHT SINGLE QUOTATION MARK}or",
            "state of cote d'or",
            "state of cote d'azur",
            True,
        ),
        ("washington, d.c.", "washington, d.c. area", "washington state area", True),
        ("भारत", "गणराज्य भारत।", "गणराज्य भूटान", True),
        # The correction changes the known name by one edit, or not at all.
        (
            "central africa",
            "central africa republik",
            "central african republic",
            False,
        ),
        ("north sudan", "republc of norh sudan", "republic of north sudan", False),
        # The whole query is the name, which an exact match answers.
        ("south korea", "south korea", "north korea", False),
        # Up to three letters may be cut off.
        ("chi", "republic of (chi)", "republic of china", False),
        # The longest name is the one that the text gives.
        ("guiné", "republic of guiné-bissau", "republic of guinea-bissau", False),
    ],
)
def test_correction_that_replaces_a_known_name(known, typed, corrected, replaced):
    store = MockEntityStore(names={known: ["known"], "guiné-bissau": ["found"]})
    kept = without_replaced_names(typed, corrected, ["found"], store)
    assert kept == ([] if replaced else ["found"])
    if replaced:
        # The entity that has the known name is kept.
        assert without_replaced_names(typed, corrected, ["known"], store) == ["known"]
