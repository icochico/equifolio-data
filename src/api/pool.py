"""A small thread-safe pool of reusable connections for the API's sync handlers.

Handlers run in uvicorn's threadpool, so each request borrows a connection for
its own use and hands it back after. Neither a ClickHouse client nor a psycopg
connection may run two queries at once, so a borrowed one is never shared.
"""
from __future__ import annotations

import queue
from collections.abc import Callable, Iterator
from contextlib import contextmanager


class Pool:
    def __init__(self, factory: Callable[[], object], max_idle: int,
                 close: Callable[[object], None] = lambda c: c.close()):
        self._factory = factory
        self._close = close
        # LIFO: the warmest connection goes out first; idle extras stay cold.
        self._idle: queue.LifoQueue = queue.LifoQueue(maxsize=max_idle)

    def get(self):
        try:
            return self._idle.get_nowait()
        except queue.Empty:
            return self._factory()

    def put(self, conn) -> None:
        try:
            self._idle.put_nowait(conn)
        except queue.Full:
            self.discard(conn)

    def discard(self, conn) -> None:
        try:
            self._close(conn)
        except Exception:  # noqa: BLE001 - already broken; nothing to save
            pass

    @contextmanager
    def borrow(self, broken: tuple[type[BaseException], ...] = ()) -> Iterator[object]:
        """Lend a connection; one that raised one of `broken` is dropped, not kept."""
        conn = self.get()
        try:
            yield conn
        except broken:
            self.discard(conn)
            raise
        except BaseException:
            self.put(conn)
            raise
        else:
            self.put(conn)

    def clear(self) -> None:
        while True:
            try:
                self.discard(self._idle.get_nowait())
            except queue.Empty:
                return
