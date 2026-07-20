"""API-key storage. Uses Postgres (the api_keys table) when DATABASE_URL is set,
so keys minted by the CLI are visible to a separately-running API process; falls
back to a process-local dict for dev/tests with no database.
"""
from __future__ import annotations

import os

# dev/test fallback: key_hash -> plan name (used only when DATABASE_URL is unset)
_DEV_STORE: dict[str, str] = {}


def _pg() -> bool:
    return bool(os.environ.get("DATABASE_URL"))


def store(key_hash: str, plan: str, email: str) -> None:
    if not _pg():
        _DEV_STORE[key_hash] = plan
        return
    from src.db import pg

    conn = pg.connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO api_keys (key_hash, plan, email) VALUES (%s, %s, %s) "
                "ON CONFLICT (key_hash) DO UPDATE SET plan = EXCLUDED.plan",
                (key_hash, plan, email),
            )
        conn.commit()
    finally:
        conn.close()


def lookup_plan(key_hash: str) -> str | None:
    if not _pg():
        return _DEV_STORE.get(key_hash)
    from src.db import pg

    conn = pg.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT plan FROM api_keys WHERE key_hash = %s AND active", (key_hash,))
            row = cur.fetchone()
        return row[0] if row else None
    finally:
        conn.close()
