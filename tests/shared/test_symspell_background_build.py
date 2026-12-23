"""A background warm-up gives way to queries until one needs the index."""

import threading
import warnings
from pathlib import Path

import pytest
from symspellpy import SymSpell

from resolvekit import Resolver
from resolvekit.core._warmup import background_warmup, in_background_warmup
from resolvekit.core.engine.decision import ThresholdDecisionPolicy
from resolvekit.core.engine.runner import PipelineRunner
from resolvekit.shared.sources import symspell_base
from resolvekit.shared.sources._symspell_index import SymSpellIndex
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


def test_query_does_not_wait_for_the_buckets(
    dictionary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once the names are loaded, only an explicit warm-up waits for the rest."""
    source = _Source("s", "geo", dictionary)
    source._ensure_built()
    monkeypatch.setattr(symspell_base, "_PACE_SECONDS", 0.0)
    paused, wait = threading.Event(), source._buckets_wanted.wait

    def wait_until_wanted(timeout: float | None = None) -> bool:
        paused.set()
        return wait(30)

    monkeypatch.setattr(source._buckets_wanted, "wait", wait_until_wanted)

    def build() -> None:
        with background_warmup():
            source.warm()

    thread = threading.Thread(target=build, daemon=True)
    thread.start()
    assert paused.wait(10)

    assert [item.term for item in source.spelling_suggestions("nmae7")] == ["name7"]
    index = source._sym_spell
    assert index is not None
    assert index._deferred

    source.warm()
    assert not index._deferred
    thread.join(10)


def test_close_does_not_wait_for_the_buckets(monkeypatch: pytest.MonkeyPatch) -> None:
    """The warm-up is an operation, and close() frees nothing while one runs."""
    building, release, closed = (threading.Event() for _ in range(3))

    def build_buckets(self: SymSpellIndex, pace: object = None) -> None:
        building.set()
        release.wait(30)

    monkeypatch.setattr(SymSpellIndex, "build_buckets", build_buckets)
    monkeypatch.setattr(Resolver, "_close_runtime", lambda self: closed.set())
    resolver = Resolver.from_modules(module_ids=["geo.countries"])
    try:
        assert building.wait(10)
        resolver.close()
        assert closed.is_set()
    finally:
        release.set()
        monkeypatch.undo()
        resolver._close_runtime()


def test_large_dictionary_is_indexed_before_the_first_query(
    dictionary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(symspell_base, "_SCAN_MAX_NAMES", 49)
    source = _Source("s", "geo", dictionary)
    source._ensure_built()
    assert source._sym_spell is not None
    assert not source._sym_spell._deferred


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


class _ExclusiveBackend(PipelineRunner):
    """An injected backend whose ``warm()`` rejects overlapping builds."""

    def __init__(self) -> None:
        super().__init__(
            store=None,
            decision_policy=ThresholdDecisionPolicy(
                confidence_threshold=0.7, min_gap=0.1
            ),
        )
        self.busy = threading.Lock()
        self.started, self.release = threading.Event(), threading.Event()

    def warm(self) -> None:
        if not self.busy.acquire(blocking=False):
            raise RuntimeError("overlapping build")
        try:
            self.started.set()
            self.release.wait(30)
        finally:
            self.busy.release()


def test_warm_up_calls_to_an_injected_backend_never_overlap() -> None:
    backend = _ExclusiveBackend()
    errors: list[Exception] = []
    with Resolver(runner=backend) as resolver:
        assert backend.started.wait(10)

        def explicit() -> None:
            try:
                resolver.warm()
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=explicit, daemon=True)
        thread.start()
        thread.join(0.2)
        waited = thread.is_alive()
        backend.release.set()
        thread.join(10)

    assert waited
    assert errors == []


@pytest.mark.parametrize(
    ("version", "warned_lines"),
    [("6.7.7", []), ("6.8.0", []), ("6.9.0", ["3", "6"]), ("6.10.2", ["3", "6"])],
)
def test_tab_separated_build_skips_malformed_lines(
    version: str,
    warned_lines: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each symspellpy version keeps its own choice of warning or silence."""
    path = tmp_path / "symspell.dict"
    path.write_text(
        f"new york\t7\nno count\nbad\tx\n\nparis\t3\textra\nbig\t{2**63}\n", "utf-8"
    )
    monkeypatch.setattr(symspell_base, "_pkg_version", lambda name: version)
    source = _Source("s", "geo", str(path))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        source.warm()

    assert [str(w.message).split(":")[-2] for w in caught] == warned_lines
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
