"""SEC HTTP throttle + retry/backoff."""
from __future__ import annotations

import urllib.error

import pytest

from src.ingest import sec


def test_backoff_grows_and_caps():
    ds = [sec._backoff(a) for a in range(6)]
    assert ds[0] < ds[1] < ds[2]            # grows
    assert all(d <= 8.25 for d in ds)       # capped (8 + max jitter)
    assert ds[0] >= 0.5                       # base


def test_retry_delay_honors_retry_after():
    err = urllib.error.HTTPError("u", 429, "slow down", {"Retry-After": "7"}, None)
    assert sec._retry_delay(err, 0) == 7.0
    no_hdr = urllib.error.HTTPError("u", 503, "", {}, None)
    assert sec._retry_delay(no_hdr, 0) >= 0.5   # falls back to backoff


def test_throttle_enforces_min_interval(monkeypatch):
    slept = []
    clock = [100.0]
    monkeypatch.setattr(sec.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(sec.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(sec, "_last_request", 100.0)      # last call "just happened"
    sec._throttle()
    assert slept and abs(slept[0] - sec._MIN_INTERVAL) < 1e-9


def _http_error(code):
    return urllib.error.HTTPError("u", code, "err", {}, None)


def test_get_retries_transient_then_succeeds(monkeypatch):
    monkeypatch.setattr(sec, "_throttle", lambda: None)
    monkeypatch.setattr(sec.time, "sleep", lambda s: None)
    calls = {"n": 0}

    class _Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"ok"

    def fake_open(req, timeout=30):
        calls["n"] += 1
        if calls["n"] < 3:
            raise _http_error(429)     # rate-limited twice
        return _Resp()

    monkeypatch.setattr(sec.urllib.request, "urlopen", fake_open)
    assert sec._get("https://x") == b"ok" and calls["n"] == 3


def test_get_gives_up_after_max_retries(monkeypatch):
    monkeypatch.setattr(sec, "_throttle", lambda: None)
    monkeypatch.setattr(sec.time, "sleep", lambda s: None)
    monkeypatch.setattr(sec.urllib.request, "urlopen",
                        lambda req, timeout=30: (_ for _ in ()).throw(_http_error(503)))
    with pytest.raises(urllib.error.HTTPError):
        sec._get("https://x")


def test_get_does_not_retry_client_errors(monkeypatch):
    monkeypatch.setattr(sec, "_throttle", lambda: None)
    calls = {"n": 0}

    def fake_open(req, timeout=30):
        calls["n"] += 1
        raise _http_error(404)          # not in _RETRY_STATUS

    monkeypatch.setattr(sec.urllib.request, "urlopen", fake_open)
    with pytest.raises(urllib.error.HTTPError):
        sec._get("https://x")
    assert calls["n"] == 1              # tried once, no retry
