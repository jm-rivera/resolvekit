"""Fixed-size SQLite pool shared by the store and its finalizer."""

import os
import sqlite3
from collections import deque
from collections.abc import Callable
from threading import Condition


class SQLitePool:
    """Stop admitting readers on close. Let outstanding leases finish normally."""

    def __init__(self, size: int, connect: Callable[[], sqlite3.Connection]):
        self._owner = os.getpid()
        self._available = Condition()
        self._closed = False
        self._idle: deque[sqlite3.Connection] = deque()
        self.on_drained: Callable[[], None] | None = None
        try:
            for _ in range(size):
                self._idle.append(connect())
        except BaseException:
            for conn in self._idle:
                conn.close()
            raise
        self._remaining = size

    def acquire(self) -> sqlite3.Connection:
        if self._owner != os.getpid():
            raise RuntimeError("Open a new SQLiteEntityStore after fork")
        with self._available:
            while not self._idle and not self._closed:
                # A finite wait lets older Windows Pythons handle interrupts.
                self._available.wait(timeout=5.0)
            if self._closed:
                raise RuntimeError("SQLiteEntityStore has been closed")
            return self._idle.popleft()

    def release(self, conn: sqlite3.Connection) -> None:
        # A child can finalize an inherited iterator even without using the store.
        if self._owner != os.getpid():
            return
        with self._available:
            if not self._closed:
                self._idle.append(conn)
                self._available.notify()
                return
        self._retire(conn)

    def close(self) -> None:
        # A forked child must not run a parent's cleanup or acquire inherited locks.
        if self._owner != os.getpid():
            return
        with self._available:
            if self._closed:
                return
            self._closed = True
            idle, self._idle = self._idle, deque()
            self._available.notify_all()
        for conn in idle:
            self._retire(conn)

    def _retire(self, conn: sqlite3.Connection) -> None:
        # Count idle and borrowed connections until close actually completes.
        conn.close()
        with self._available:
            self._remaining -= 1
            drained = self._remaining == 0
        if drained and self.on_drained is not None:
            self.on_drained()
