"""Private catalogue lifetime is shared, runtime state is not."""

import threading

import pytest

from resolvekit import Resolver


@pytest.mark.parametrize("parent_first", [False, True])
def test_private_catalogue_lifetime(parent_first):
    parent = Resolver.from_records(
        [{"name": "North", "sku": "018"}],
        name="name",
        codes=["sku"],
        cache=False,
        warm=False,
    )
    child = parent.augment(
        [{"sku": "018", "alias": "Northwind"}],
        link_on=["sku"],
        add_aliases="alias",
        cache=False,
    )
    base, overlay = (p.load_path for p in child._selection.packs)
    first, last = (parent, child) if parent_first else (child, parent)
    first.close()
    first.close()
    assert base.is_dir()
    assert overlay.is_dir() == parent_first
    with last:
        assert last.resolve_id("Northwind" if parent_first else "North") == "custom/0"
    assert not base.exists()
    assert not overlay.exists()


@pytest.mark.parametrize("background", [True, False])
def test_close_waits_for_private_store_warmup(monkeypatch, background):
    resolver = Resolver.from_records(
        [{"name": "North"}], name="name", cache=False, warm=False
    )
    path = resolver._selection.bases[0].load_path
    started, finish = threading.Event(), threading.Event()

    def warm():
        started.set()
        finish.wait(5)

    monkeypatch.setattr(resolver._runner, "warm", warm)
    if background:
        resolver._start_background_warmup()
    else:
        threading.Thread(target=resolver.warm).start()
    assert started.wait(5)
    closer = threading.Thread(target=resolver.close)
    closer.start()
    try:
        closer.join(0.05)
        assert closer.is_alive() and path.is_dir()
    finally:
        finish.set()
        closer.join(5)
    assert not path.exists()


def test_last_streaming_reader_retains_private_directory():
    resolver = Resolver.from_records([{"name": "North"}], name="name", cache=False)
    path = resolver._selection.bases[0].load_path
    names = resolver.store_for_domain("custom").iter_names()
    next(names)
    resolver.close()
    assert path.is_dir()
    list(names)
    assert not path.exists()


def test_private_reopen_reserves_parent_data_before_open(monkeypatch):
    parent = Resolver.from_records(
        [{"name": "North", "sku": "018"}],
        name="name",
        codes=["sku"],
        cache=False,
        warm=False,
    )
    original = Resolver.from_datapacks
    path = parent._selection.bases[0].load_path

    def close_and_open(**kwargs):
        parent.close()
        assert path.is_dir()
        return original(**kwargs)

    monkeypatch.setattr(Resolver, "from_datapacks", close_and_open)
    with parent.augment(
        [{"sku": "018", "alias": "Northwind"}],
        link_on=["sku"],
        add_aliases="alias",
        cache=False,
    ) as child:
        assert child.resolve_id("Northwind") == "custom/0"
    assert not path.exists()


def test_inherited_close_does_not_consult_cache_or_delete_private_data(monkeypatch):
    resolver = Resolver.from_records(
        [{"name": "North"}], name="name", cache=False, warm=False
    )
    assert resolver.resolve_id("North") == "custom/0"
    path = resolver._selection.bases[0].load_path
    with monkeypatch.context() as child:
        child.setattr(resolver, "_owner_pid", -1)
        resolver.close()
        with pytest.raises(RuntimeError, match="closed"):
            resolver.resolve_id("North")
        assert path.is_dir()
    resolver._runner.close()
    assert not path.exists()


def test_directory_without_readers_is_released_on_close(tmp_path):
    from resolvekit.core.api.loading.selection import SharedDirectory

    private = tmp_path / "private"
    private.mkdir()
    resolver = Resolver.from_records(
        [{"name": "North"}], name="name", cache=False, warm=False
    )
    readers, resolver._readers = resolver._readers, ()
    resolver._retain_directory(SharedDirectory(private))
    resolver._readers = readers
    assert private.is_dir()
    resolver.close()
    assert not private.exists()
