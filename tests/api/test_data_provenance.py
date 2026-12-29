"""Shipped modules versus user data in the code-alias merge rule and code lookup."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import pytest

import resolvekit
from resolvekit import AmbiguousResolutionError, Resolver
from resolvekit.core.byod.build import build_byod_pack
from resolvekit.core.byod.intake import RecordSchema
from resolvekit.core.module_registry import get_module_path

# Codes outside iso2/iso3, or with a named reason to differ from the sweep.
_EXTRA_CODES = {"AC": "country/ATG"}  # FIPS code for Antigua and Barbuda
_SKIPPED_CODES = {
    # "NA" is a missing-value marker, and no index holds Namibia under it.
    "NA",
}


def _country_codes(resolver: Resolver) -> dict[str, str]:
    codes = dict(_EXTRA_CODES)
    for record in resolver.store_for("geo").list_entities_by_type("geo.country"):
        for code in record.codes:
            if code.system in {"iso2", "iso3"}:
                codes.setdefault(code.value.upper(), record.entity_id)
    return {code: eid for code, eid in codes.items() if code not in _SKIPPED_CODES}


def test_shipped_aliases_leave_country_codes_resolved() -> None:
    # Takes about two seconds: one resolve per iso2 and iso3 code.
    resolver = resolvekit.default()
    codes = _country_codes(resolver)
    assert {"AUS", "CAF", "NCL", "EC", "TL", "AC"} <= codes.keys()
    got = {code: resolver.resolve(code, as_result=True).entity_id for code in codes}
    assert {c: eid for c, eid in got.items() if eid != codes[c]} == {}


@contextmanager
def _user_base_pack(alias: str) -> Iterator[Path]:
    records = [{"name": "Example Commission", "alias": alias}]
    yield build_byod_pack(
        records=records,
        schema=RecordSchema.resolve(records, name="name", aliases="alias"),
        domain="org",
        namespace="org",
        pack_type="base",
        on_miss="mint",
        cache=False,
    ).pack_dir


@contextmanager
def _user_overlay_pack(alias: str) -> Iterator[Path]:
    with (
        Resolver.from_modules(module_ids=["org.governments"], warm=False) as org,
        org.augment(
            [{"oecd:agency": "NOR:7", "labels": [alias]}],
            link_on=["oecd:agency"],
            add_aliases="labels",
            cache=False,
            on_miss="error",
        ) as augmented,
    ):
        # augment() serves one domain, so reuse its overlay beside a geo module.
        # Its private directory lives only while the resolver is open.
        yield augmented._loaded_overlays[-1].base_path


@pytest.mark.parametrize(
    ("user_pack", "alias_owner"),
    [
        # Composes into one store with the shipped org modules.
        (_user_base_pack, "org/0"),
        (_user_overlay_pack, "org/oecd:agency:NOR:7"),
    ],
)
def test_user_alias_beside_shipped_modules_conflicts_with_code(
    user_pack: Callable[[str], AbstractContextManager[Path]], alias_owner: str
) -> None:
    shipped: list[str | Path] = [
        get_module_path(m) for m in ("geo.countries", "org.governments")
    ]
    with Resolver.from_datapacks(datapack_paths=shipped, warm=False) as resolver:
        assert resolver.resolve("AUS", as_result=True).entity_id == "country/AUS"
    with (
        user_pack("AUS") as pack,
        Resolver.from_datapacks(
            datapack_paths=[*shipped, pack], warm=False
        ) as resolver,
    ):
        result = resolver.resolve("AUS", as_result=True)
        assert result.is_ambiguous
        assert {"country/AUS", alias_owner} <= {c.entity_id for c in result.candidates}


@pytest.mark.parametrize(
    ("context", "expected"),
    [
        ({"country": "BR"}, "org/oecd:agency:BRA:17"),
        ({"parent_ids": ["country/BRA"]}, "org/oecd:agency:BRA:17"),
        ({"country": "FR"}, None),
        ({}, None),
    ],
)
def test_numeric_agency_alias_needs_its_donor(
    context: dict[str, object], expected: str | None
) -> None:
    with Resolver.from_modules(module_ids=["org.governments"], warm=False) as r:
        ids = {
            c.entity_id
            for c in r.resolve("1", context=context, as_result=True).candidates
        }
        assert (
            (expected in ids)
            if expected
            else not any(eid.startswith("org/oecd:agency:BRA:") for eid in ids)
        )


@pytest.mark.parametrize("code", ["DEM", "DEM9"])
def test_user_codes_in_explicit_only_systems_match_bare_text(code: str) -> None:
    # "DEM" takes the code-shape lookup, "DEM9" the org exact code source.
    with Resolver.from_records(
        [{"id": "d", "name": "Democratic Party", "code": code}],
        domain="org",
        name="name",
        id="id",
        codes={"fec:party": "code"},
        cache=False,
        warm=False,
    ) as resolver:
        assert resolver.resolve(code, as_result=True).entity_id == "org/d"


def test_user_code_in_explicit_only_system_collides_with_other_system() -> None:
    records = [
        {"name": "First", "party": "COM", "country": None},
        {"name": "Second", "party": None, "country": "COM"},
    ]
    # to= takes the code-shape lookup, which must see the fec:party row.
    with (
        Resolver.from_records(
            records,
            domain="org",
            name="name",
            codes={"fec:party": "party", "iso3": "country"},
            cache=False,
            warm=False,
        ) as resolver,
        pytest.raises(AmbiguousResolutionError),
    ):
        resolver.resolve("COM", to="iso3")


@pytest.mark.parametrize(
    ("case", "shipped"),
    [
        ("bundled_at_manifest_path", True),
        ("bundled_copy_elsewhere", False),
        ("remote_in_download_cache", True),
        ("unknown_module", False),
    ],
)
def test_shipped_module_classification(
    case: str, shipped: bool, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from resolvekit.core.api.loading.store_builder import is_shipped
    from resolvekit.core.module_registry import get_canonical_manifest_paths

    module_id, canonical = next(iter(get_canonical_manifest_paths().items()))
    module_id, base_path, distribution = {
        "bundled_at_manifest_path": (module_id, canonical, "bundled"),
        "bundled_copy_elsewhere": (module_id, tmp_path, "bundled"),
        "remote_in_download_cache": (module_id, tmp_path, "remote"),
        "unknown_module": ("thirdparty.module", canonical, "remote"),
    }[case]
    loaded = SimpleNamespace(
        module_id=module_id,
        base_path=base_path,
        metadata=SimpleNamespace(distribution=distribution),
    )
    assert is_shipped(loaded) is shipped  # type: ignore[arg-type]
