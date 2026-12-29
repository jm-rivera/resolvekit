"""Fixed-size SQLite pool shared by the store and its finalizer."""

import inspect
import os
import sqlite3
import weakref
from collections import deque
from collections.abc import Callable
from contextlib import ExitStack
from threading import Condition, RLock

from resolvekit.core.errors_base import ResolverClosedError

_pools: weakref.WeakSet["SQLitePool"] = weakref.WeakSet()

# Connections a forked child inherited. SQLite forbids using them across fork,
# and garbage collection would close them, which can checkpoint or delete the
# parent's WAL. The child keeps them referenced and never touches them.
_inherited: list[sqlite3.Connection] = []


def _reset_pools_after_fork() -> None:
    for pool in list(_pools):
        pool._reset_after_fork()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_pools_after_fork)


class SQLitePool:
    """Stop admitting readers on close. Let outstanding leases finish normally.

    A forked child gets an empty pool with a fresh lock and opens its own
    connections on demand.
    """

    def __init__(self, size: int, connect: Callable[[], sqlite3.Connection]):
        self._size = size
        # A bound method would keep its store alive through the store's finalizer.
        self._connect: Callable[[], Callable[[], sqlite3.Connection] | None] = (
            weakref.WeakMethod(connect)
            if inspect.ismethod(connect)
            else lambda: connect
        )
        self._new_lock()
        self._closed = False
        self._draining = False
        self._idle: deque[sqlite3.Connection] = deque()
        # Connections this process opened and has not yet closed.
        self._live: set[sqlite3.Connection] = set()
        self.on_drained = ExitStack()
        try:
            for _ in range(size):
                conn = connect()
                self._idle.append(conn)
                self._live.add(conn)
        except BaseException:
            for conn in self._idle:
                conn.close()
            raise
        _pools.add(self)

    def _new_lock(self) -> None:
        # A finalizer can close the pool on a thread that already holds the lock.
        self._lock = RLock()
        self._available = Condition(self._lock)

    def lease(self) -> "_Lease":
        return _Lease(self)

    def acquire(self) -> sqlite3.Connection:
        with self._lock:
            while not self._idle and len(self._live) >= self._size:
                if self._closed or self._draining:
                    raise ResolverClosedError("SQLiteEntityStore has been closed")
                # A finite wait lets older Windows Pythons handle interrupts.
                self._available.wait(timeout=5.0)
            if self._closed:
                raise ResolverClosedError("SQLiteEntityStore has been closed")
            if self._idle:
                # The last connection returned has recent pages in its cache.
                return self._idle.pop()
            connect = self._connect()
            if connect is None:
                raise ResolverClosedError("SQLiteEntityStore has been closed")
            conn = connect()
            self._live.add(conn)
            return conn

    def call_on_drained(self, release: Callable[[], None]) -> None:
        """Run *release* once every connection is closed, or now if they are."""
        with self._lock:
            if not self._closed or self._live:
                self.on_drained.callback(release)
                return
        release()

    def stop_waiting(self) -> None:
        """During shutdown, let active operations use free capacity but never block."""
        with self._lock:
            self._draining = True
            self._available.notify_all()

    def release(self, conn: sqlite3.Connection) -> None:
        with self._lock:
            if conn not in self._live:
                # Leased before a fork. It belongs to the parent process.
                _inherited.append(conn)
                return
            if not self._closed:
                self._idle.append(conn)
                self._available.notify()
                return
        self._retire(conn)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            idle, self._idle = self._idle, deque()
            drained = not self._live
            self._available.notify_all()
        for conn in idle:
            self._retire(conn)
        if drained:
            self.on_drained.close()

    def _retire(self, conn: sqlite3.Connection) -> None:
        # Count idle and borrowed connections until close completes.
        conn.close()
        with self._lock:
            self._live.discard(conn)
            drained = not self._live
        if drained:
            self.on_drained.close()

    def _reset_after_fork(self) -> None:
        # Only the forking thread survives, so the inherited lock may be held
        # by a thread that no longer exists. Replace it before anything else.
        self._new_lock()
        _inherited.extend(self._live)
        self._live = set()
        self._idle = deque()
        # Backing files belong to the parent, so the child must not remove them.
        self.on_drained = ExitStack()


class _Lease:
    """Hold one connection for a ``with`` block. Every store read takes one."""

    __slots__ = ("_conn", "_pool")

    def __init__(self, pool: SQLitePool) -> None:
        self._pool = pool

    def __enter__(self) -> sqlite3.Connection:
        self._conn = self._pool.acquire()
        return self._conn

    def __exit__(self, *exc_info: object) -> None:
        self._pool.release(self._conn)
