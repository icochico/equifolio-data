"""Which symbols the peer queries leave out, worked out once and kept.

The three /peers queries leave out tickers that are not common stock, listed
notes, and companies whose industry code misdescribes them. The lists are the
same for every company, yet each request built them again, the first one three
times: the nightly fair-value job asks for ~2,900 companies and spent 1,845 s
on it. They are held here for fifteen minutes, as old as the market caps they
filter may be (DDL 053).

Held per process: each API worker works them out for itself.
"""
from __future__ import annotations

import threading
import time

from src.api import queries

TTL_SECONDS = 900

_lock = threading.Lock()
#: (when it lapses, the lists), replaced whole, so a reader without the lock
#: sees one complete set.
_held: tuple[float, queries.LeftOut] | None = None


def _fresh() -> queries.LeftOut | None:
    held = _held
    return held[1] if held is not None and time.monotonic() < held[0] else None


def get(client) -> queries.LeftOut:
    """The lists as SQL literals. One request works them out while any others
    wait for its answer; a failed read is raised, and nothing is kept."""
    global _held
    lists = _fresh()
    if lists is not None:
        return lists
    with _lock:
        lists = _fresh()
        if lists is None:
            started = time.monotonic()
            lists = queries.LeftOut(*(_literals(client.query(sql).result_rows)
                                      for sql in queries.LEFT_OUT_READS))
            _held = (started + TTL_SECONDS, lists)
    return lists


def _literals(rows) -> str:
    """What goes inside IN (...): the symbols quoted, or a query of no rows."""
    quoted = ("'" + r[0].replace("\\", "\\\\").replace("'", "\\'") + "'" for r in sorted(rows))
    return ", ".join(quoted) or "SELECT '' WHERE 0"


def reset() -> None:
    global _held
    _held = None
