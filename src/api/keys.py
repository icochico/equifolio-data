"""API-key storage. Uses Postgres (the api_keys table) when DATABASE_URL is set,
so keys minted by the CLI/admin API are visible to a separately-running API
process; falls back to a process-local dict for dev/tests with no database.
"""
from __future__ import annotations

import os
import threading
import time

from src.api.pool import Pool

# dev/test fallback: key_hash -> {plan, email, active}
_DEV_STORE: dict[str, dict] = {}

# Every /v1 request looks its key up. A valid key's plan is kept this long, so
# a revocation or plan change made by another process (the CLI, a second API
# worker) takes effect within PLAN_CACHE_TTL seconds; one made through this
# process's own revoke/set_plan_* takes effect at once. Unknown keys are not
# cached, so a key minted a moment ago works on its first request.
PLAN_CACHE_TTL = 60
_PLAN_CACHE_MAX = 10_000
_plan_cache: dict[str, tuple[str, float]] = {}
_plan_lock = threading.Lock()


def _now() -> float:
    return time.monotonic()


def _new_lookup_conn():  # pragma: no cover - needs a live server
    from src.db import pg

    conn = pg.connect()
    conn.autocommit = True  # a pooled connection never sits idle in a transaction
    return conn


# Lookups reuse connections instead of a TCP connect plus SCRAM auth each time.
_LOOKUP_POOL = Pool(lambda: _new_lookup_conn(), max_idle=8)


def _forget(key_hash: str | None = None) -> None:
    with _plan_lock:
        if key_hash is None:
            _plan_cache.clear()
        else:
            _plan_cache.pop(key_hash, None)


def _reset_for_tests() -> None:
    _forget()
    _LOOKUP_POOL.clear()


def _pg() -> bool:
    return bool(os.environ.get("DATABASE_URL"))


def store(key_hash: str, plan: str, email: str) -> None:
    if not _pg():
        _DEV_STORE[key_hash] = {"plan": plan, "email": email, "active": True}
        return
    from src.db import pg

    conn = pg.connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO api_keys (key_hash, plan, email) VALUES (%s, %s, %s) "
                "ON CONFLICT (key_hash) DO UPDATE SET plan = EXCLUDED.plan, active = true",
                (key_hash, plan, email),
            )
        conn.commit()
        _forget(key_hash)
    finally:
        conn.close()


def lookup_plan(key_hash: str) -> str | None:
    if not _pg():
        rec = _DEV_STORE.get(key_hash)
        return rec["plan"] if rec and rec["active"] else None
    import psycopg

    now = _now()
    hit = _plan_cache.get(key_hash)
    if hit is not None and hit[1] > now:
        return hit[0]
    # Twice at most: a pooled connection the server closed while it sat idle
    # fails once and is dropped; the retry opens a fresh one.
    for attempt in (1, 2):
        try:
            with _LOOKUP_POOL.borrow(broken=(psycopg.Error,)) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT plan FROM api_keys WHERE key_hash = %s AND active",
                                (key_hash,))
                    row = cur.fetchone()
            break
        except psycopg.OperationalError:
            if attempt == 2:
                raise
    plan = row[0] if row else None
    with _plan_lock:
        if plan is None:
            _plan_cache.pop(key_hash, None)
        else:
            if len(_plan_cache) >= _PLAN_CACHE_MAX:
                _plan_cache.clear()
            _plan_cache[key_hash] = (plan, now + PLAN_CACHE_TTL)
    return plan


def revoke(key_hash: str) -> bool:
    """Deactivate a key. Returns True if a key was found."""
    if not _pg():
        rec = _DEV_STORE.get(key_hash)
        if rec is None:
            return False
        rec["active"] = False
        return True
    from src.db import pg

    conn = pg.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE api_keys SET active = false WHERE key_hash = %s", (key_hash,))
            found = cur.rowcount > 0
        conn.commit()
        _forget(key_hash)
        return found
    finally:
        conn.close()


def set_plan_by_email(email: str, plan: str, customer_id: str | None = None) -> int:
    """Set the plan (and optionally link the Stripe customer) for every key of an
    email. Used on subscription upgrade. Returns keys updated."""
    if not _pg():
        n = 0
        for r in _DEV_STORE.values():
            if r["email"] == email:
                r["plan"] = plan
                if customer_id:
                    r["stripe_customer_id"] = customer_id
                n += 1
        return n
    from src.db import pg

    conn = pg.connect()
    try:
        with conn.cursor() as cur:
            if customer_id:
                cur.execute("UPDATE api_keys SET plan = %s, stripe_customer_id = %s "
                            "WHERE email = %s", (plan, customer_id, email))
            else:
                cur.execute("UPDATE api_keys SET plan = %s WHERE email = %s", (plan, email))
            n = cur.rowcount
        conn.commit()
        _forget()
        return n
    finally:
        conn.close()


def set_plan_by_customer(customer_id: str, plan: str) -> int:
    """Set the plan for every key linked to a Stripe customer (subscription update
    or cancellation). Returns keys updated."""
    if not _pg():
        n = 0
        for r in _DEV_STORE.values():
            if r.get("stripe_customer_id") == customer_id:
                r["plan"] = plan
                n += 1
        return n
    from src.db import pg

    conn = pg.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE api_keys SET plan = %s WHERE stripe_customer_id = %s",
                        (plan, customer_id))
            n = cur.rowcount
        conn.commit()
        _forget()
        return n
    finally:
        conn.close()


def list_keys(email: str | None = None) -> list[dict]:
    """Key metadata (never the plaintext key). Optionally filtered by email."""
    if not _pg():
        return [{"key_hash": h, "plan": r["plan"], "email": r["email"], "active": r["active"]}
                for h, r in _DEV_STORE.items() if email is None or r["email"] == email]
    from src.db import pg

    conn = pg.connect()
    try:
        with conn.cursor() as cur:
            if email is None:
                cur.execute("SELECT key_hash, plan, email, active, created_at "
                            "FROM api_keys ORDER BY created_at DESC")
            else:
                cur.execute("SELECT key_hash, plan, email, active, created_at "
                            "FROM api_keys WHERE email = %s ORDER BY created_at DESC", (email,))
            return [{"key_hash": kh, "plan": p, "email": e, "active": a,
                     "created_at": str(ts)} for kh, p, e, a, ts in cur.fetchall()]
    finally:
        conn.close()
