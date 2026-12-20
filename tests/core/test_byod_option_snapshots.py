"""Import options retain their values when user callbacks mutate the originals."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from resolvekit import Resolver
from resolvekit.core.byod import build
from resolvekit.core.byod.result import AugmentResult
from resolvekit.core.store import EntityStore


class _AliasedMapping(dict[str, str]):
    def copy(self) -> dict[str, str]:
        return self


class _Rows:
    def __init__(self, row: dict[str, str], mutate: Callable[[], None]) -> None:
        self.row = row
        self.mutate = mutate

    def iter_rows(self, *, named: bool) -> Iterator[dict[str, str]]:
        assert named
        self.mutate()
        yield self.row


def _unexpected_build(*args: object, **kwargs: object) -> None:
    pytest.fail("Expected the ordinary-input cache entry to be reused")


@pytest.fixture
def base() -> Iterator[Resolver]:
    with Resolver.from_records(
        [
            {"id": "copper", "name": "Copper Finch", "sku": "A1"},
            {"id": "silver", "name": "Silver Finch", "sku": "B2"},
        ],
        name="name",
        id="id",
        codes=["sku"],
        cache=False,
        warm=False,
    ) as resolver:
        yield resolver


@pytest.mark.parametrize("cache", [False, True])
@pytest.mark.parametrize("changed_option", ["control", "columns", "aliases", "link"])
def test_augment_row_callback_preserves_options(
    cache: bool,
    changed_option: str,
    base: Resolver,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    row = {"primary": "A1", "other": "B2", "alias": "Sunbird", "alt": "Blue Jay"}
    link_on = ["sku"]
    columns = {"sku": "primary"}
    aliases = ["alias"]

    def augment(data: object) -> AugmentResult:
        return base.augment(
            data,
            link_on=link_on,
            columns=columns,
            add_aliases=aliases,
            return_report=True,
            cache=cache,
        )

    def mutate() -> None:
        if changed_option == "columns":
            columns["sku"] = "other"
        elif changed_option == "aliases":
            aliases[:] = ["alt"]
        elif changed_option == "link":
            link_on[:] = ["unknown"]

    if cache:
        with augment([row]).resolver:
            pass
        monkeypatch.setattr(build, "_run_build", _unexpected_build)

    report = augment(_Rows(row, mutate))
    with report.resolver as child:
        assert (report.linked, report.minted, report.skipped, report.ambiguous) == (
            1,
            0,
            0,
            0,
        )
        assert report.errors == []
        assert child.resolve_id("Sunbird") == "custom/copper"
        assert child.resolve_id("Blue Jay") is None


@pytest.mark.parametrize("cache", [False, True])
@pytest.mark.parametrize("changed", [False, True], ids=["control", "changed"])
def test_from_records_row_callback_preserves_code_mapping(
    cache: bool, changed: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RESOLVEKIT_CACHE_DIR", str(tmp_path))
    row = {"primary": "A1", "other": "B2", "alias": "Sunbird"}
    codes = _AliasedMapping(sku="primary")

    def import_records(data: object) -> Resolver:
        return Resolver.from_records(
            data, name="alias", codes=codes, cache=cache, warm=False
        )

    def mutate() -> None:
        if changed:
            codes["sku"] = "other"

    if cache:
        with import_records([row]):
            pass
        monkeypatch.setattr(build, "_run_build", _unexpected_build)

    with import_records(_Rows(row, mutate)) as resolver:
        assert resolver.resolve_id("A1", from_system="sku") == "custom/0"
        assert resolver.resolve_id("B2", from_system="sku") is None


def test_from_records_row_callback_preserves_option_lists() -> None:
    names = ["first", "second"]
    aliases = ["local"]
    codes = ["sku"]
    attrs = ["color"]

    def mutate() -> None:
        names.reverse()
        aliases.clear()
        codes.clear()
        attrs.clear()

    row = {
        "first": "Copper Finch",
        "second": "Silver Finch",
        "local": "Sunbird",
        "sku": "A1",
        "color": "red",
    }
    with Resolver.from_records(
        _Rows(row, mutate),
        name=names,
        aliases=aliases,
        codes=codes,
        attrs=attrs,
        cache=False,
        warm=False,
    ) as resolver:
        assert resolver.resolve("Sunbird", to="name") == "Copper Finch"
        assert resolver.resolve("A1", from_system="sku", to="color") == "red"


@pytest.mark.parametrize("hook", ["store_for_domain", "code_systems", "descriptor"])
def test_augment_store_callbacks_preserve_options(
    hook: str, base: Resolver, monkeypatch: pytest.MonkeyPatch
) -> None:
    link_on = ["sku"]
    columns = {"sku": "primary"}
    add_codes = _AliasedMapping(extra="code")
    add_aliases = ["alias"]
    add_attrs = ["color"]

    def mutate() -> None:
        link_on.append("unknown")
        columns["sku"] = "other"
        add_codes["extra"] = "other"
        add_aliases.clear()
        add_attrs.clear()

    store = base.store_for_domain("custom")
    get_systems = store.code_systems

    def store_for_domain(domain: str) -> EntityStore:
        assert domain == "custom"
        mutate()
        return store

    def code_systems() -> frozenset[str]:
        mutate()
        return get_systems()

    if hook == "descriptor":

        def bind(_resolver: Resolver) -> Callable[[str], EntityStore]:
            mutate()
            return lambda domain: store

        monkeypatch.setattr(Resolver, "store_for_domain", property(bind))
    elif hook == "store_for_domain":
        monkeypatch.setattr(base, hook, store_for_domain)
    else:
        monkeypatch.setattr(store, hook, code_systems)

    report = base.augment(
        [
            {
                "primary": "A1",
                "other": "B2",
                "code": "C3",
                "alias": "Sunbird",
                "color": "red",
            }
        ],
        link_on=link_on,
        columns=columns,
        add_codes=add_codes,
        add_aliases=add_aliases,
        add_attrs=add_attrs,
        return_report=True,
        cache=False,
    )
    with report.resolver as child:
        assert report.linked == 1
        assert child.resolve_id("Sunbird") == "custom/copper"
        assert child.resolve("C3", from_system="extra", to="color") == "red"


def test_snapshot_preserves_column_lookup_and_code_iteration(base: Resolver) -> None:
    backing = {"SKU": "primary"}

    class Columns(dict[str, str]):
        def get(self, key: str, default: str | None = None) -> str | None:  # ty: ignore[invalid-method-override]
            return backing.get(key.upper(), default)

    class Codes(list[str]):
        def __iter__(self) -> Iterator[str]:
            return (code.lower() for code in super().__iter__())

    with base.augment(
        _Rows(
            {"primary": "A1", "other": "B2", "extra": "X1"},
            lambda: backing.update(SKU="other"),
        ),
        link_on=["sku"],
        columns=Columns(SKU="primary"),
        add_codes=Codes(["EXTRA"]),
        cache=False,
    ) as child:
        assert child.resolve_id("X1", from_system="extra") == "custom/copper"
