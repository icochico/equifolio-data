"""Postgres schema migration runner: applies src/db/postgres/NNN_*.sql in order.

Idempotent (CREATE TABLE IF NOT EXISTS), mirrors load/migrate.py for ClickHouse.
Discovery/ordering is pure and tested; `apply` needs a live connection.

CLI:  python -m src.db.migrate_pg
"""
from __future__ import annotations

import os
import re

DDL_DIR = os.path.join(os.path.dirname(__file__), "postgres")
_NUM = re.compile(r"^(\d+)_.+\.sql$")


def discover(ddl_dir: str = DDL_DIR) -> list[tuple[int, str]]:
    """Return (number, path) for each NNN_*.sql, ordered by number."""
    found: list[tuple[int, str]] = []
    for name in os.listdir(ddl_dir):
        m = _NUM.match(name)
        if m:
            found.append((int(m.group(1)), os.path.join(ddl_dir, name)))
    return sorted(found)


def apply(conn, ddl_dir: str = DDL_DIR) -> int:  # pragma: no cover - needs Postgres
    """Apply every migration file (whole file per execute). Returns file count."""
    n = 0
    with conn.cursor() as cur:
        for _, path in discover(ddl_dir):
            cur.execute(open(path).read())
            n += 1
    conn.commit()
    return n


if __name__ == "__main__":  # pragma: no cover
    from src.db import pg

    print(f"applied {apply(pg.connect())} postgres migration files")
