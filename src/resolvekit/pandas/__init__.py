"""The ``resolvekit`` accessor of a pandas Series::

    df["iso3"] = df["country"].resolvekit.resolve("iso3")

``import resolvekit`` adds it too if pandas is already imported. This module adds it
whatever the order::

    import resolvekit.pandas
"""

from resolvekit._pandas_integration import register

register()

__all__: list[str] = []
