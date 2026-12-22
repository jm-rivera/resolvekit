"""A background warm-up gives way to queries until one needs the index."""

import threading
from pathlib import Path

import pytest
from symspellpy import SymSpell

from resolvekit import Resolver
from resolvekit.core._warmup import background_warmup, in_background_warmup
from resolvekit.shared.sources import symspell_base
from resolvekit.shared.sources.symspell_base import SymSpellSource


class _Source(SymSpellSource):
    def supports(self, domain_pack_id: str) -> bool:
        return True


@pytest.fixture
def dictionary(tmp_path: Path) -> str:
    path = tmp_path / "symspell.dict"
    path.write_text("".join(f"name{i}\t1\n" for i in range(50)), encoding="utf-8")
    return str(path)


def _start_paused_build(
    source: SymSpellSource, monkeypatch: pytest.MonkeyPatch
) -> threading.Thread:
    """Start a background build that pauses for good unless the index is wanted."""
    monkeypatch.setattr(symspell_base, "_PACE_SECONDS", 0.0)
    owner = source.__dict__.get("_symspell_provider") or source
    paused = threading.Event()
    wait = owner._wanted.wait

    def wait_until_wanted(timeout: float | None = None) -> bool:
        paused.set()
        return wait(30)

    monkeypatch.setattr(owner._wanted, "wait", wait_until_wanted)

    def build() -> None:
        with background_warmup():
            source.warm()

    thread = threading.Thread(target=build, daemon=True)
    thread.start()
    assert paused.wait(10)
    assert not source._built
    return thread


def test_query_ends_the_pauses_of_a_background_build(
    dictionary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _Source("s", "geo", dictionary)
    thread = _start_paused_build(source, monkeypatch)

    source._ensure_built()

    thread.join(10)
    assert source._sym_spell is not None
    assert source._sym_spell.word_count == 50


def test_query_on_a_borrowing_source_reaches_the_provider(
    dictionary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _Source("provider", "geo", dictionary)
    borrower = _Source("borrower", "geo")
    borrower.share_symspell_from(provider)
    thread = _start_paused_build(borrower, monkeypatch)

    borrower._ensure_built()

    thread.join(10)
    assert borrower._sym_spell is provider._sym_spell is not None


def test_foreground_build_never_pauses(
    dictionary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(symspell_base, "_PACE_SECONDS", 0.0)
    source = _Source("s", "geo", dictionary)
    monkeypatch.setattr(
        source._wanted, "wait", lambda timeout=None: pytest.fail("paused")
    )

    source.warm()

    assert source._built


def test_only_the_resolver_warm_up_thread_is_background(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[bool, bool] = {}
    done = threading.Event()

    def warm(self: SymSpellSource) -> None:
        main = threading.current_thread() is threading.main_thread()
        seen[main] = in_background_warmup()
        if not main:
            done.set()

    monkeypatch.setattr(SymSpellSource, "warm", warm)
    with Resolver.auto() as resolver:
        assert done.wait(10)
        resolver.warm()

    assert seen == {False: True, True: False}


def test_explicit_warm_up_overtakes_the_background_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started, release = threading.Event(), threading.Event()

    def warm(self: SymSpellSource) -> None:
        if in_background_warmup():
            started.set()
            release.wait(30)

    monkeypatch.setattr(SymSpellSource, "warm", warm)
    with Resolver.auto() as resolver:
        assert started.wait(10)
        explicit = threading.Thread(target=resolver.warm, daemon=True)
        explicit.start()
        explicit.join(10)
        finished = not explicit.is_alive()
        release.set()

    assert finished


def test_tab_separated_build_skips_malformed_lines(tmp_path: Path) -> None:
    path = tmp_path / "symspell.dict"
    path.write_text(
        f"new york\t7\nno count\nbad\tx\n\nparis\t3\textra\nbig\t{2**63}\n", "utf-8"
    )
    source = _Source("s", "geo", str(path))

    with pytest.warns(UserWarning, match="not a 64-bit integer") as caught:
        source.warm()

    assert [str(w.message).split(":")[-2] for w in caught] == ["3", "6"]

    assert source._sym_spell is not None
    assert source._sym_spell.words == {"new york": 7, "paris": 3}


def test_build_does_not_need_a_stream_loader(
    dictionary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """symspellpy 6.7 only loads dictionaries from a path."""
    monkeypatch.setattr(
        SymSpell, "load_dictionary", lambda *args, **kwargs: pytest.fail("called")
    )
    source = _Source("s", "geo", dictionary)

    source.warm()

    assert source._sym_spell is not None
    assert source._sym_spell.word_count == 50
