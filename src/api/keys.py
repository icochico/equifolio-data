"""API-key storage. Postgres in production; a process-local dict for dev/tests so
the auth flow works before Postgres is wired. Swap `lookup_plan`/`store` for
SQLAlchemy queries against an `api_keys(key_hash, plan, email, created_at)` table.
"""
from __future__ import annotations

# key_hash -> plan name
_DEV_STORE: dict[str, str] = {}


def store(key_hash: str, plan: str, email: str) -> None:
    _DEV_STORE[key_hash] = plan  # TODO: INSERT INTO api_keys ... (Postgres)


def lookup_plan(key_hash: str) -> str | None:
    return _DEV_STORE.get(key_hash)  # TODO: SELECT plan FROM api_keys WHERE key_hash = ...
