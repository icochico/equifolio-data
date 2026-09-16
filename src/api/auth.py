"""API-key auth core: mint / hash / verify + plan limits.

Keys are shown once (`ak_...`); only their SHA-256 is stored (in Postgres) with a
plan. High-entropy random keys don't need a slow password hash — SHA-256 + a
constant-time compare is correct and fast. Pure stdlib, fully unit-tested; the
Postgres storage lives in `keys.py`, the Redis limiter in `ratelimit.py`.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

KEY_PREFIX = "ak_"


@dataclass(frozen=True)
class Plan:
    name: str
    daily_requests: int
    history_years: int | None  # None = full history
    #: First-party key: our own dashboard and back-office, not a customer.
    #: Internal keys may be served data we hold under an internal-use-only
    #: licence; external plans may not. See `api/licensing.py`.
    internal: bool = False


PLANS: dict[str, Plan] = {
    "free": Plan("free", daily_requests=100, history_years=1),
    "pro": Plan("pro", daily_requests=10_000, history_years=None),
    # Not sold. Minted for the dashboard and internal tooling, which are covered
    # by the internal-use terms of the free price feeds; a customer key never is.
    "internal": Plan("internal", daily_requests=1_000_000, history_years=None,
                     internal=True),
}


def mint_key() -> tuple[str, str]:
    """Return (plaintext key shown once, sha256 hex to store)."""
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    return key, hash_key(key)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def verify(key: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_key(key), stored_hash)


def plan_for(name: str) -> Plan:
    return PLANS.get(name, PLANS["free"])


def history_floor(plan: Plan) -> str | None:
    """Earliest date (ISO) a plan may query, or None for full history."""
    if plan.history_years is None:
        return None
    floor = datetime.now(UTC).date() - timedelta(days=365 * plan.history_years)
    return floor.isoformat()
