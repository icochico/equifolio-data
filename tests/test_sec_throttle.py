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
    monkeypatch.delenv("REDIS_URL", raising=False)       # process-local path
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
        def __init__(self): self.sent = False
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n=-1):           # data once, then end of stream
            if self.sent:
                return b""
            self.sent = True
            return b"ok"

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


def test_default_budget_leaves_headroom_under_the_per_ip_limit():
    # The SEC's 10/s is per IP and shared with the stock-comparison app (2/s).
    assert sec._MIN_INTERVAL >= 1 / 8


def test_shared_budget_spaces_requests_across_processes():
    """Two independent clients reserving slots from one Redis are spaced by the
    interval between them, not each within itself."""
    import os

    url = os.environ.get("REDIS_URL", "redis://localhost:6379/15")
    redis = pytest.importorskip("redis")
    try:
        a = redis.from_url(url, socket_connect_timeout=1)
        a.ping()
    except Exception:
        pytest.skip("no Redis")
    b = redis.from_url(url)
    key, pause = "test:sec:slot", "test:sec:pause"
    a.delete(key, pause)
    sa, sb = a.register_script(sec._RESERVE), b.register_script(sec._RESERVE)
    # Read the reserved slot itself after each call, not the wait. The wait is
    # the slot less the time the call happened, so it shrinks by however long
    # the machine took between calls — under load that exceeded the old 10ms
    # slack and failed a throttle that was working. The property that matters
    # is that slots are never closer than the interval, whichever client asks.
    slots = []
    for i in range(6):
        (sa if i % 2 == 0 else sb)(keys=[key, pause], args=[100_000])
        slots.append(int(a.get(key)))
    for prev, nxt in zip(slots, slots[1:]):
        assert nxt - prev >= 100_000
    # A shared pause pushes every caller past it.
    t = a.time()
    a.set(pause, (t[0] + 5) * 1_000_000 + t[1])
    assert sa(keys=[key, pause], args=[100_000]) >= 4_900_000
    a.delete(key, pause)


def test_s3_access_denied_is_not_found_not_a_rate_limit(monkeypatch):
    """A missing Archives key (a holiday's daily index) comes back 403
    AccessDenied from S3. It must read as 404: no retries, no shared pause."""
    import gzip
    import io

    monkeypatch.setattr(sec, "_throttle", lambda: None)
    paused = []
    monkeypatch.setattr(sec, "_signal_limit", lambda: paused.append(1))
    calls = {"n": 0}
    body = gzip.compress(b"<Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>")

    def fake_open(req, timeout=30):
        calls["n"] += 1
        raise urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(body))

    monkeypatch.setattr(sec.urllib.request, "urlopen", fake_open)
    with pytest.raises(urllib.error.HTTPError) as ei:
        sec._get("https://www.sec.gov/Archives/edgar/daily-index/2024/QTR4/form.20241225.idx")
    assert ei.value.code == 404 and calls["n"] == 1 and not paused


def test_the_rate_limit_page_still_pauses(monkeypatch):
    import io

    monkeypatch.setattr(sec, "_throttle", lambda: None)
    monkeypatch.setattr(sec.time, "sleep", lambda s: None)
    paused = []
    monkeypatch.setattr(sec, "_signal_limit", lambda: paused.append(1))
    page = b"<html>Your Request Rate Threshold Exceeded</html>"
    monkeypatch.setattr(sec.urllib.request, "urlopen",
                        lambda req, timeout=30: (_ for _ in ()).throw(
                            urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(page))))
    with pytest.raises(urllib.error.HTTPError):
        sec._get("https://x")
    assert paused


def test_a_trickling_response_is_cut_at_the_deadline(monkeypatch):
    """Each read returns a little data, so no per-read timeout fires; the
    whole-response deadline must end it and let _get retry."""
    monkeypatch.setattr(sec, "_throttle", lambda: None)
    monkeypatch.setattr(sec.time, "sleep", lambda s: None)
    clock = [0.0]
    monkeypatch.setattr(sec.time, "monotonic", lambda: clock[0])

    class _Trickle:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n=-1):
            clock[0] += 50            # each read takes 50s
            return b"x"               # ...and never ends

    monkeypatch.setattr(sec.urllib.request, "urlopen", lambda req, timeout=30: _Trickle())
    with pytest.raises(TimeoutError):
        sec._get("https://x")


def test_compressed_responses_are_decoded(monkeypatch):
    import gzip
    import zlib

    assert sec._decode(gzip.compress(b"payload"), "gzip") == b"payload"
    assert sec._decode(zlib.compress(b"payload"), "deflate") == b"payload"
    assert sec._decode(b"payload", None) == b"payload"


class _Body:
    """A response with a body and headers, read once."""

    def __init__(self, body, headers=None, error=None):
        self.body, self.headers, self.error = body, headers or {}, error

    def __enter__(self): return self
    def __exit__(self, *a): return False

    def read(self, n=-1):
        if self.error:
            raise self.error
        out, self.body = self.body, b""
        return out


def _serve(monkeypatch, responses):
    monkeypatch.setattr(sec, "_throttle", lambda: None)
    monkeypatch.setattr(sec.time, "sleep", lambda s: None)
    left = list(responses)
    monkeypatch.setattr(sec.urllib.request, "urlopen", lambda req, timeout=30: left.pop(0))
    return left


def test_a_response_cut_on_the_wire_is_asked_for_again(monkeypatch):
    """28 live polls failed whole on a cut gzip stream in one month: only
    URLError and TimeoutError were retried."""
    import gzip
    import http.client

    whole = gzip.compress(b"the filing" * 500)
    gz = {"Content-Encoding": "gzip"}
    left = _serve(monkeypatch, [
        _Body(whole[:40], gz),                                       # EOFError
        _Body(b"", error=ConnectionResetError()),
        _Body(b"", error=http.client.IncompleteRead(b"x")),
        _Body(whole, gz)])
    assert sec._get("https://x") == b"the filing" * 500 and not left


def test_a_body_shorter_than_announced_is_not_a_filing(monkeypatch):
    left = _serve(monkeypatch, [_Body(b"half", {"Content-Length": "8"}),
                                _Body(b"half+end", {"Content-Length": "8"})])
    assert sec._get("https://x") == b"half+end" and not left


def test_a_bad_url_is_not_retried(monkeypatch):
    import http.client

    monkeypatch.setattr(sec, "_throttle", lambda: None)
    with pytest.raises(http.client.InvalidURL):
        sec._get("https://www.sec.gov/a path")


def test_the_sunday_jobs_share_one_submissions_read(monkeypatch, tmp_path):
    import os
    import time

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    asked = []
    monkeypatch.setattr(sec, "_get", lambda url: asked.append(url) or b'{"name": "ACME"}')
    for _ in range(3):
        assert sec.submissions("42", max_age_hours=12) == {"name": "ACME"}
    assert len(asked) == 1
    sec.submissions("42")                       # the live paths always ask
    assert len(asked) == 2
    copy = next(tmp_path.rglob("*.json.gz"))
    os.utime(copy, (time.time() - 13 * 3600,) * 2)
    sec.submissions("42", max_age_hours=12)     # too old
    assert len(asked) == 3
    copy.write_bytes(b"cut")                    # unreadable
    assert sec.submissions("42", max_age_hours=12) == {"name": "ACME"}
