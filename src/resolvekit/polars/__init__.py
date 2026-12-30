"""The ``resolvekit`` namespace of Polars expressions and Series::

    df.with_columns(iso3=pl.col("country").resolvekit.resolve("iso3"))
    df["country"].resolvekit.resolve("iso3")

``import resolvekit`` adds both too if Polars is already imported. This module adds them
whatever the order::

    import resolvekit.polars
"""

from resolvekit._polars_integration import register

register()

__all__: list[str] = []
