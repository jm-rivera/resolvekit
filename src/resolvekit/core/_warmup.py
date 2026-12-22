"""Tell index builds whether they run in a resolver's background warm-up."""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

_background: ContextVar[bool] = ContextVar("background_warmup", default=False)


@contextmanager
def background_warmup() -> Generator[None]:
    """Mark builds in this context as work that should give way to queries."""
    token = _background.set(True)
    try:
        yield
    finally:
        _background.reset(token)


def in_background_warmup() -> bool:
    return _background.get()
