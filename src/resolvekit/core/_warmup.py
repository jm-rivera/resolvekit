"""Tell index builds whether they run in a resolver's background warm-up."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar

# The work to do after the warm-up that runs in this context, if there is one.
_after: ContextVar[list[Callable[[], None]] | None] = ContextVar(
    "background_warmup", default=None
)


@contextmanager
def background_warmup() -> Generator[None]:
    """Mark builds in this context as work that should give way to queries.

    Tasks that the builds pass to ``run_after_warmup`` run once the context ends.
    """
    after: list[Callable[[], None]] = []
    token = _after.set(after)
    try:
        yield
    finally:
        _after.reset(token)
    for task in after:
        task()


def in_background_warmup() -> bool:
    return _after.get() is not None


def run_after_warmup(task: Callable[[], None]) -> bool:
    """Leave *task* for when the background warm-up in this context has ended.

    A resolver frees its files only when no operation is running, and its warm-up
    is one. Work that needs no store should not hold that up. Returns False
    without a background warm-up, and the caller then runs *task* itself.
    """
    after = _after.get()
    if after is None:
        return False
    after.append(task)
    return True
