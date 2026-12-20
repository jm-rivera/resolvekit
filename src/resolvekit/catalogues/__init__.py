"""Opt-in catalogues built from bundled records."""

import json
from importlib.resources import files

from resolvekit.core.api import Resolver

__all__ = ["development_finance"]


def development_finance(*, cache: bool = True, warm: bool = False) -> Resolver:
    """Open the bundled DFO and UN organization catalogue offline.

    The resolver covers DFO organizations and DAC aggregates, with UN System
    organization identifiers where available. It supports the code systems
    ``dcid``, ``dac``, and ``undata:org``.
    """
    source = files(__package__).joinpath("data", "development_finance.json")
    records = json.loads(source.read_text(encoding="utf-8"))
    return Resolver.from_records(
        records,
        domain="org",
        namespace="dfo_graph",
        name="name",
        id="id",
        aliases="aliases",
        codes={"dcid": "dcid", "dac": "dac_code", "undata:org": "undata_org"},
        entity_type="entity_type",
        cache=cache,
        warm=warm,
    )
