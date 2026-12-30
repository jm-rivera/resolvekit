"""Opt-in catalogues built from bundled records."""

import json
from importlib.resources import files

from resolvekit._core.api import Resolver

__all__ = ["china_statistical_areas_2023", "development_finance"]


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


def china_statistical_areas_2023(*, cache: bool = True, warm: bool = False) -> Resolver:
    """Open the verified subset of Chinese statistical areas as of June 2023.

    Use the 12-digit NBS code with system ``cn:nbs:2023`` or a Data Commons
    identifier with ``dcid``. These historical statistical units are separate
    from the legal administrative hierarchy and the default geographic packs.
    """
    source = files(__package__).joinpath("data", "china_statistical_areas_2023.json")
    return Resolver.from_records(
        json.loads(source.read_text(encoding="utf-8")),
        namespace="cn_nbs_2023",
        name="name",
        id="code",
        aliases="aliases",
        codes={"cn:nbs:2023": "code", "dcid": "dcid"},
        attrs=["parent_code", "parent_name", "unit_type", "as_of"],
        cache=cache,
        warm=warm,
    )
