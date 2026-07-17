"""Postgres migration discovery: ordered NNN_*.sql, and the api schema is found."""
from __future__ import annotations

import os

from src.db import migrate_pg


def test_discover_orders_by_number(tmp_path):
    for name in ("002_b.sql", "001_a.sql", "notes.txt", "010_c.sql"):
        (tmp_path / name).write_text("SELECT 1;")
    nums = [n for n, _ in migrate_pg.discover(str(tmp_path))]
    assert nums == [1, 2, 10]  # numeric order, non-matching file ignored


def test_finds_the_api_schema():
    files = [os.path.basename(p) for _, p in migrate_pg.discover()]
    assert "001_api.sql" in files
