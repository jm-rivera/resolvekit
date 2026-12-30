"""The ``resolvekit`` accessor of a pandas Series::

    df["iso3"] = df["country"].resolvekit.resolve("iso3")

``import resolvekit`` adds it too if pandas is already imported. This module adds it
whatever the order::

    import resolvekit.pandas
"""

# Waits for another thread that is still importing the package. Both threads would
# otherwise import its private modules in different orders, and block each other.
import resolvekit  # noqa: F401  # The wait is the purpose.
from resolvekit._pandas_integration import register

register()

__all__: list[str] = []
