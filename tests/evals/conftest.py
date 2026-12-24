"""Fixtures shared by evaluation tests."""

from resolvekit import Resolver

RECORDS = [
    {"key": "A17", "name": "Aster Marine", "alias": "Aster Boats", "reg": "777"},
    {"key": "B28", "name": "Tern Tools", "alias": "Aster Tern", "reg": "888"},
]


def companies(records=RECORDS, **kwargs):
    return Resolver.from_records(
        records,
        id="key",
        name="name",
        aliases="alias",
        codes=["reg"],
        namespace="company",
        cache=False,
        warm=False,
        **kwargs,
    )
