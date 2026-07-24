"""ClickHouse DDL migration runner.

Numbered `.sql` files under src/db/clickhouse/ddl are applied in order. Statements
are `CREATE TABLE IF NOT EXISTS`, so re-applying is a no-op (idempotent). Migration
discovery/ordering is pure and tested; `apply` needs a live ClickHouse client.

CLI:  python -m src.load.migrate            # applies all (needs ClickHouse)
"""
from __future__ import annotations

import os
import re

DDL_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "db", "clickhouse", "ddl")
_NUM = re.compile(r"^(\d+)_.+\.sql$")


def discover(ddl_dir: str = DDL_DIR) -> list[tuple[int, str]]:
    """Return (number, path) for each NNN_*.sql, ordered by number."""
    found: list[tuple[int, str]] = []
    for name in os.listdir(ddl_dir):
        m = _NUM.match(name)
        if m:
            found.append((int(m.group(1)), os.path.join(ddl_dir, name)))
    return sorted(found)


def statements(path: str) -> list[str]:
    """Split a .sql file into individual statements (';' split), dropping
    comment-only lines. Comment lines are removed per-line rather than per-chunk,
    so a statement preceded by a comment (e.g. the file header) isn't discarded."""
    sql = open(path).read()
    out: list[str] = []
    for chunk in sql.split(";"):
        code = "\n".join(ln for ln in chunk.splitlines()
                         if not ln.strip().startswith("--")).strip()
        if code:
            out.append(code)
    return out


def apply(client, ddl_dir: str = DDL_DIR) -> int:  # pragma: no cover - needs ClickHouse
    """Apply all migrations via a clickhouse-connect client. Returns count."""
    n = 0
    for _, path in discover(ddl_dir):
        for stmt in statements(path):
            client.command(stmt)
            n += 1
    return n


if __name__ == "__main__":  # pragma: no cover
    import clickhouse_connect

    client = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
        database=os.environ.get("CLICKHOUSE_DB", "findata"),
    )
    print(f"applied {apply(client)} statements")
