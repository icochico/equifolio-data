"""Refuse to run in production on credentials that only make sense on a laptop.

`.env.example`, the Compose defaults and CI all use the same placeholder
secrets (`change_me`, `ci-admin-token`). They are fine on a laptop and in CI;
on a server they are the first thing anyone tries. With `APP_ENV=production`
the API and the scheduler check them at startup and exit instead of serving.
"""
from __future__ import annotations

import os
import sys

#: Values that appear in this repository and therefore are public.
KNOWN_PLACEHOLDERS = {"change_me", "ci-admin-token", "changeme", "password", "admin"}

#: Every credential the platform reads, and the shortest acceptable value.
SECRETS: dict[str, int] = {
    "POSTGRES_PASSWORD": 16,
    "CLICKHOUSE_PASSWORD": 16,
    "REDIS_PASSWORD": 16,
    "ADMIN_TOKEN": 32,
}


def is_production(env: dict[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return env.get("APP_ENV", "").strip().lower() == "production"


def problems(env: dict[str, str] | None = None) -> list[str]:
    """What is unsafe about this environment for production; empty outside it."""
    env = dict(os.environ) if env is None else env
    if not is_production(env):
        return []
    out: list[str] = []
    for key, min_len in SECRETS.items():
        value = env.get(key, "")
        if not value:
            out.append(f"{key} is not set")
        elif value.lower() in KNOWN_PLACEHOLDERS:
            out.append(f"{key} is a placeholder from the repository")
        elif len(value) < min_len:
            out.append(f"{key} is shorter than {min_len} characters")
    if not env.get("SEC_USER_AGENT", "").strip() or "example.com" in env.get("SEC_USER_AGENT", ""):
        out.append("SEC_USER_AGENT must name a real contact; the SEC blocks anonymous crawlers")
    return out


def enforce(component: str) -> None:
    """Print each problem and exit non-zero if there are any."""
    found = problems()
    if found:
        for p in found:
            print(f"[{component}] production config: {p}", file=sys.stderr)
        print(f"[{component}] refusing to start: {len(found)} unsafe setting(s)", file=sys.stderr)
        raise SystemExit(1)
