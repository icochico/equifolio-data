"""Alert dispatch for pipeline health.

Posts a message to ALERT_WEBHOOK_URL (Slack/Discord-compatible `{"text": ...}`)
when a job starts failing or goes stale — and once more when it recovers. State is
kept in Redis so an every-5-minute check doesn't re-alert on the same incident and
so alerts survive a restart; without Redis it degrades to in-process memory.

`format_alert` and `changed_states` are pure and tested; `dispatch` does I/O.
"""
from __future__ import annotations

import json
import os
import urllib.request

_KEY = "alerts:state"
_MEM: dict[str, str] = {}
_CLIENT = None


def _redis():
    global _CLIENT
    url = os.environ.get("REDIS_URL")
    if not url:
        return None
    if _CLIENT is None:
        import redis

        _CLIENT = redis.from_url(url, decode_responses=True)
    return _CLIENT


def load_state() -> dict[str, str]:
    """job -> last alerted state."""
    r = _redis()
    if r is None:
        return dict(_MEM)
    raw = r.get(_KEY)
    return json.loads(raw) if raw else {}


def save_state(state: dict[str, str]) -> None:
    r = _redis()
    if r is None:
        _MEM.clear()
        _MEM.update(state)
        return
    r.set(_KEY, json.dumps(state))


def changed_states(checks: list[dict], previous: dict[str, str]) -> list[dict]:
    """Checks whose state differs from the last alerted state — i.e. new incidents
    and recoveries. Everything else is an ongoing condition we already reported."""
    out = []
    for c in checks:
        if previous.get(c["job"]) != c["state"]:
            out.append(c)
    return out


def format_alert(check: dict) -> str:
    job, state = check["job"], check["state"]
    if state == "ok":
        return f":white_check_mark: findata *{job}* recovered"
    icon = ":rotating_light:" if state == "failing" else ":warning:"
    detail = check.get("detail") or state
    return f"{icon} findata *{job}* is *{state}* — {detail}"


def post_webhook(text: str, url: str | None = None, timeout: int = 10) -> bool:
    url = url or os.environ.get("ALERT_WEBHOOK_URL", "")
    if not url:
        return False
    body = json.dumps({"text": text}).encode()
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout):  # noqa: S310
            return True
    except Exception:  # noqa: BLE001 - alerting must never break the caller
        return False


def dispatch(report: dict) -> list[str]:
    """Alert on state changes since the last dispatch. Returns the messages sent."""
    checks = report.get("checks", [])
    previous = load_state()
    sent: list[str] = []
    unsent: set[str] = set()
    for c in changed_states(checks, previous):
        # don't announce "recovered" for a job we never alerted on
        if c["state"] == "ok" and c["job"] not in previous:
            continue
        msg = format_alert(c)
        if post_webhook(msg):
            sent.append(msg)
        elif os.environ.get("ALERT_WEBHOOK_URL"):
            # A post that failed is not an alert sent: with the new state saved
            # the next run saw no change and the incident was never announced.
            unsent.add(c["job"])
    state = {c["job"]: c["state"] for c in checks if c["job"] not in unsent}
    save_state(state | {j: previous[j] for j in unsent if j in previous})
    return sent
