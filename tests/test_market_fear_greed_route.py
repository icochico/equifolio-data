"""GET /v1/market/fear-greed: the market-wide reading, its signals and history."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps, keys  # noqa: E402
from src.api.main import app  # noqa: E402
from src.api.routes import data as routes  # noqa: E402
from src.transform import market_fear_greed as M  # noqa: E402

TODAY = date(2026, 10, 22)   # a Thursday


def _stored(n=800):
    """n stored sessions ending yesterday: a steady rally, no options yet."""
    rows = []
    for i in range(n):
        rows.append({"dt": str(TODAY - timedelta(days=n - i)), "momentum_125d": i / n,
                     "strength_52w": 0.1, "breadth_200d": 0.5, "vix_vs_50d": -i / n,
                     "put_call_oi": 1.0 if i >= n - 22 else None, "safe_haven_20d": 0.0,
                     "universe_n": 500})
    for r in M.score_rows(rows, start=rows[0]["dt"]):
        rows[[x["dt"] for x in rows].index(r["dt"])].update(
            score=r["score"], label=r["label"], confidence=r["confidence"])
    return rows


_BARS = {"^GSPC": [100.0] * 125, "^VIX": [20.0] * 125, "SPY": [100.0] * 125, "IEF": [100.0] * 125}


@pytest.fixture
def stored(monkeypatch):
    rows = _stored()
    monkeypatch.setattr(M, "read_rows", lambda ch, days, today: [dict(r) for r in rows])
    monkeypatch.setattr(M, "read_bars", lambda ch, today: _BARS)
    monkeypatch.setattr(routes, "_market_today", lambda: TODAY)
    return rows


def _key(plan: str) -> dict:
    key, h = auth.mint_key()
    keys.store(h, plan, f"{plan}@example.com")
    return {"X-API-Key": key}


def _get(qs: str = "", plan: str = "internal"):
    app.dependency_overrides[deps.get_client] = lambda: object()
    try:
        return TestClient(app).get(f"/v1/market/fear-greed?{qs}", headers=_key(plan))
    finally:
        app.dependency_overrides.pop(deps.get_client, None)


def test_internal_key_gets_the_latest_reading_and_history(stored):
    r = _get("days=30")
    assert r.status_code == 200
    b = r.json()
    assert b["dt"] == stored[-1]["dt"] and b["live"] is False and b["redistributable"] is False
    assert b["score"] == stored[-1]["score"] and b["label"] in ("Greed", "Extreme Greed")
    assert b["confidence"] == 83.3 and len(b["components"]) == 5
    assert b["missing"][0].startswith("Put/call open interest")
    days = [p["dt"] for p in b["history"]]
    assert days == sorted(days) and len(days) == 29 and days[-1] == stored[-1]["dt"]


def test_customer_key_is_refused_with_the_terms(stored):
    r = _get(plan="free")
    assert r.status_code == 403 and "Yahoo" in r.json()["detail"]


def test_live_quotes_rescore_today(stored):
    b = _get("gspc=150&vix=15&spy=101&ief=100").json()
    assert b["live"] is True and b["dt"] == str(TODAY)
    momentum = next(c for c in b["components"] if c["key"] == "momentum_125d")
    assert momentum["raw"] == pytest.approx(150 / ((124 * 100 + 150) / 125) - 1, abs=1e-4)
    assert b["history"][-1]["dt"] == stored[-1]["dt"], "history stays the stored sessions"


def test_a_zero_live_level_falls_back_to_the_stored_signal(stored):
    b = _get("gspc=0").json()
    momentum = next(c for c in b["components"] if c["key"] == "momentum_125d")
    assert momentum["raw"] == pytest.approx(stored[-1]["momentum_125d"], abs=1e-4)
    # Nothing live could be computed, so there is no live session to show.
    assert b["live"] is False and b["dt"] == stored[-1]["dt"]


def test_each_signal_is_explained_and_the_use_restriction_is_carried(stored):
    b = _get().json()
    assert "use_restriction" in b
    assert all(c["explanation"] for c in b["components"])


def test_live_quotes_on_a_weekend_do_not_invent_a_session(stored, monkeypatch):
    monkeypatch.setattr(routes, "_market_today", lambda: date(2026, 10, 24))   # Saturday
    b = _get("gspc=150").json()
    assert b["live"] is False and b["dt"] == stored[-1]["dt"]


def test_empty_table_reads_unavailable_not_neutral(monkeypatch):
    monkeypatch.setattr(M, "read_rows", lambda ch, days, today: [])
    monkeypatch.setattr(routes, "_market_today", lambda: TODAY)
    b = _get().json()
    assert b["score"] is None and b["label"] == "Unavailable" and b["history"] == []


def test_notes_state_the_survivorship_limit_and_the_options_start(stored):
    notes = " ".join(_get().json()["notes"])
    assert "survivors" in notes and "September 2027" in notes
