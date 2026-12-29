"""Opt-in pandas integration for resolvekit.

Importing this module registers the ``.resolvekit`` accessor on
``pd.Series``, enabling::

    import resolvekit.pandas
    df["iso3"] = df["country"].resolvekit.resolve(to="iso3")

The accessor is registered once. The core ``resolvekit`` package does not
register it, so import this module to use it.
"""

from resolvekit._pandas_integration import register

register()

__all__: list[str] = []
