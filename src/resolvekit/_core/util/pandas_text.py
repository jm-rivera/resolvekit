"""The dtype of the text columns that resolvekit gives in pandas."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pandas as pd


def text_dtype() -> pd.StringDtype:
    """Return the text dtype of the installed pandas.

    This is ``str``, or ``string`` where ``str`` stands for objects, as before
    pandas 3. A column of objects has no type without a text in it, and Arrow would
    then store it as nulls.
    """
    import pandas as pd

    dtype = pd.Series([], dtype="str").dtype
    return dtype if isinstance(dtype, pd.StringDtype) else pd.StringDtype()
