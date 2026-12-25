"""Shared SEC EDGAR helpers: submissions index + document URLs.

All SEC HTTP goes through `_get`, which enforces SEC's fair-access policy — a
descriptive User-Agent, a host-wide throttle shared through Redis (so every
process together stays under 10 req/s; process-local when Redis is absent), a
shared stand-down when the SEC answers 403/429, and retry with
exponential backoff on transient failures (429/403/5xx/timeouts, honoring
`Retry-After`). This keeps market-wide ownership + universe runs from being
rate-limited or IP-blocked. Stdlib only.
"""
from __future__ import annotations

import http.client
import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
import zlib

UA = os.environ.get("SEC_USER_AGENT", "findata/0.1 (contact: dev@example.com)")

# SEC's fair-access limit is 10 requests/second PER IP, not per process. Every
# findata process on this host (the scheduler, the API, a hand-run backfill)
# draws on one budget, and the stock-comparison app claims 2/s of the same IP.
# Default 7/s leaves that headroom. SEC_MIN_INTERVAL still overrides directly.
_RATE = float(os.environ.get("SEC_RATE_PER_SEC", "7"))
_MIN_INTERVAL = float(os.environ.get("SEC_MIN_INTERVAL", str(1.0 / _RATE)))
_MAX_RETRIES = int(os.environ.get("SEC_MAX_RETRIES", "4"))
_RETRY_STATUS = {403, 429, 500, 502, 503, 504}
#: How long every process stands down after the SEC says "slow down".
_PAUSE_ON_LIMIT = float(os.environ.get("SEC_PAUSE_SECONDS", "60"))

_lock = threading.Lock()
_last_request = 0.0

_SLOT_KEY = "sec:next_slot_us"
_PAUSE_KEY = "sec:pause_until_us"

# Reserve the next request slot atomically, on Redis's clock, so processes on
# different hosts or containers cannot drift against each other. Returns the
# microseconds the caller must wait: the later of the next free slot and any
# shared pause.
_RESERVE = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000000 + tonumber(t[2])
local nxt = tonumber(redis.call('GET', KEYS[1]) or '0')
local pause = tonumber(redis.call('GET', KEYS[2]) or '0')
if nxt < now then nxt = now end
if nxt < pause then nxt = pause end
redis.call('SET', KEYS[1], nxt + tonumber(ARGV[1]), 'PX', 120000)
return nxt - now
"""

_redis_client = None
_redis_failed_at = 0.0
_reserve_script = None


def _shared():
    """The Redis client behind the shared budget, or None to fall back to the
    process-local throttle. A failed connection is retried after a minute, not
    on every request."""
    global _redis_client, _redis_failed_at, _reserve_script
    url = os.environ.get("REDIS_URL")
    if not url or os.environ.get("SEC_SHARED_THROTTLE", "1") == "0":
        return None
    if _redis_client is None:
        if time.monotonic() - _redis_failed_at < 60 and _redis_failed_at:
            return None
        try:
            import redis

            client = redis.from_url(url, socket_timeout=2, socket_connect_timeout=2)
            client.ping()
            _redis_client = client
            _reserve_script = client.register_script(_RESERVE)
        except Exception:  # noqa: BLE001 - no Redis means local throttling, not failure
            _redis_failed_at = time.monotonic()
            return None
    return _redis_client


def _throttle_local() -> None:
    """Block until at least _MIN_INTERVAL has passed since this process's last request."""
    global _last_request
    with _lock:
        wait = _MIN_INTERVAL - (time.monotonic() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()


def _throttle() -> None:
    """Wait for this request's slot in the host-wide SEC budget."""
    global _redis_client
    client = _shared()
    if client is None:
        _throttle_local()
        return
    try:
        wait_us = _reserve_script(keys=[_SLOT_KEY, _PAUSE_KEY], args=[int(_MIN_INTERVAL * 1e6)],
                                  client=client)
    except Exception:  # noqa: BLE001 - Redis went away mid-run
        _redis_client = None
        _throttle_local()
        return
    if wait_us > 0:
        time.sleep(wait_us / 1e6)


def _signal_limit() -> None:
    """Tell every process to stand down: the SEC answered 403/429."""
    client = _shared()
    if client is None:
        return
    try:
        t = client.time()
        until = (t[0] + _PAUSE_ON_LIMIT) * 1_000_000 + t[1]
        client.set(_PAUSE_KEY, int(until), px=int(_PAUSE_ON_LIMIT * 1000) + 5000)
    except Exception:  # noqa: BLE001
        pass


def _backoff(attempt: int) -> float:
    """Exponential backoff with jitter: 0.5, 1, 2, 4 s (+/- jitter), capped."""
    return min(0.5 * (2 ** attempt), 8.0) + random.uniform(0, 0.25)


def _retry_delay(err: urllib.error.HTTPError, attempt: int) -> float:
    ra = err.headers.get("Retry-After") if err.headers else None
    if ra and ra.strip().isdigit():
        return float(ra)
    return _backoff(attempt)


def _is_missing_object(err: urllib.error.HTTPError) -> bool:
    """Whether a 403 is S3's AccessDenied for a missing key rather than the SEC's
    rate-limit page ("Request Rate Threshold Exceeded")."""
    import gzip

    try:
        body = err.read() or b""
    except Exception:  # noqa: BLE001
        return False
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError:
            return False
    return b"AccessDenied" in body and b"Threshold" not in body


#: Whole-response deadline. urlopen's timeout bounds each socket read, not the
#: request: a connection that trickles a byte every few seconds never times out,
#: and one hung an activist recovery run for over an hour in a single read.
_REQUEST_DEADLINE = float(os.environ.get("SEC_REQUEST_DEADLINE", "300"))


def _read_with_deadline(r, deadline: float) -> bytes:
    # read1, not read: read(n) on the buffered response keeps issuing socket
    # reads until it has n bytes, so a trickle stays inside one call and the
    # deadline below is never checked. read1 does at most one socket read.
    read = getattr(r, "read1", None) or r.read
    chunks = []
    while True:
        if time.monotonic() > deadline:
            raise TimeoutError(f"SEC response exceeded {_REQUEST_DEADLINE:.0f}s")
        chunk = read(1 << 16)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def _decode(body: bytes, encoding: str | None) -> bytes:
    """Undo the transfer compression the request asked for."""
    import gzip

    enc = (encoding or "").lower()
    if enc == "gzip" or body[:2] == b"\x1f\x8b":
        return gzip.decompress(body)
    if enc == "deflate":
        try:
            return zlib.decompress(body)
        except zlib.error:
            return zlib.decompress(body, -zlib.MAX_WBITS)  # raw deflate
    return body


class _CutShort(OSError):
    """The response ended before the length it announced."""


def _checked(body: bytes, headers) -> bytes:
    """`body`, or `_CutShort` when it is not as long as Content-Length said. A
    plain response cut on the wire was returned as if whole: 100 of 200,000
    bytes, with no error."""
    want = headers.get("Content-Length")
    if want and str(want).strip().isdigit() and len(body) != int(want):
        raise _CutShort(f"SEC response cut short: {len(body)} of {want} bytes")
    return body


#: What a connection dropped mid-response raises: a reset (OSError, with
#: URLError and TimeoutError under it), a cut chunked body (IncompleteRead, an
#: HTTPException), a cut gzip stream (EOFError, zlib.error). Only the first
#: kind was retried, and 28 live polls failed whole on a cut gzip in the month
#: to 24 December 2026. A malformed URL is ours, not the wire's.
_DROPPED = (OSError, EOFError, zlib.error, http.client.HTTPException)


def _get(url: str) -> bytes:
    ua = os.environ.get("SEC_USER_AGENT", UA)
    # SEC's fair-access guidance asks for compression; a daily index shrinks
    # about ninefold (2.17 MB -> 242 KB), so large pulls spend far less time on
    # the wire.
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Encoding": "gzip, deflate"})
    for attempt in range(_MAX_RETRIES + 1):
        _throttle()
        try:
            deadline = time.monotonic() + _REQUEST_DEADLINE
            with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 (trusted host)
                headers = getattr(r, "headers", None) or {}
                body = _checked(_read_with_deadline(r, deadline), headers)
                return _decode(body, headers.get("Content-Encoding"))
        except urllib.error.HTTPError as e:
            if e.code == 403 and _is_missing_object(e):
                # The Archives are served from S3, which answers a key that does
                # not exist (a holiday's daily index) with 403 AccessDenied, not
                # 404. That is "not found", not "slow down": no retry, no pause.
                raise urllib.error.HTTPError(e.url, 404, "Not Found (S3 AccessDenied)",
                                             e.headers, None) from e
            if e.code in (403, 429):
                _signal_limit()
            if e.code in _RETRY_STATUS and attempt < _MAX_RETRIES:
                time.sleep(_retry_delay(e, attempt))
                continue
            raise
        except http.client.InvalidURL:
            raise
        except _DROPPED:
            if attempt < _MAX_RETRIES:
                time.sleep(_backoff(attempt))
                continue
            raise
    raise RuntimeError("unreachable")  # pragma: no cover


#: The weekly jobs (annual reports, ADR ratios, guidance, organic growth) run one
#: after the other on Sunday, and each asked for every company's submissions
#: again: some 57,000 requests a week, hours of the SEC budget, for the same
#: documents. Long enough to span them, short enough that a Monday morning
#: report is not missed.
SAME_RUN_HOURS = 12


def submissions(cik: str, max_age_hours: float = 0) -> dict:
    """A company's submissions document. `max_age_hours` accepts a copy that
    another caller fetched that recently, and leaves one for the next; without
    it the document always comes from the SEC."""
    url = f"https://data.sec.gov/submissions/CIK{cik.zfill(10)}.json"
    if not max_age_hours:
        return json.loads(_get(url))
    import gzip
    from pathlib import Path

    path = (Path(os.environ.get("DATA_DIR", "./data")) / "bronze" / "sec" / "submissions_recent"
            / f"{cik.zfill(10)}.json.gz")
    try:
        if time.time() - path.stat().st_mtime < max_age_hours * 3600:
            return json.loads(gzip.decompress(path.read_bytes()))
    except (OSError, EOFError, ValueError, zlib.error):
        pass   # none yet, or unreadable: fetch it
    body = _get(url)
    out = json.loads(body)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(gzip.compress(body, 5))
        os.replace(tmp, path)
    except OSError:
        pass   # a full disk costs the copy, not the job
    return out


def recent_filings(cik: str, form: str, limit: int = 10) -> list[dict]:
    """Recent filings of `form` (e.g. '4', '13F-HR'), newest first."""
    return filings_in(submissions(cik), form, limit)


def filings_in(subs: dict, form: str, limit: int = 10) -> list[dict]:
    """`recent_filings`, from a submissions document already read."""
    r = subs.get("filings", {}).get("recent", {})
    forms = r.get("form", [])
    out: list[dict] = []
    for i, f in enumerate(forms):
        if f == form:
            out.append({
                "accession": r["accessionNumber"][i],
                "primary_doc": r["primaryDocument"][i],
                "filing_date": r["filingDate"][i],
                "report_date": r.get("reportDate", [""] * len(forms))[i],
            })
            if len(out) >= limit:
                break
    return out


def doc_url(cik: str, accession: str, doc: str) -> str:
    acc = accession.replace("-", "")
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/{doc}"


def get_text(url: str) -> str:
    return _get(url).decode("utf-8", errors="replace")


def main_document(index_url: str) -> str | None:
    """The URL of a filing's 8-K itself (not its exhibits), from the filing's
    index page; None when the index names no 8-K document."""
    import re

    idx = get_text(index_url)
    for row in re.finditer(r"<tr[^>]*>(.*?)</tr>", idx, re.S | re.I):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row.group(1), re.S | re.I)
        if len(cells) >= 4 and re.sub(r"<[^>]+>", "", cells[3]).strip() in ("8-K", "8-K/A"):
            href = re.search(r'href="([^"]+)"', cells[2])
            if href:
                return "https://www.sec.gov" + href.group(1).replace("/ix?doc=", "")
    return None


def full_submission(cik: str, accession: str) -> str:
    """The complete SGML submission (`{accession}.txt`) for a filing — one request
    that carries every document, so accession-driven ingest needs no submissions.json
    or index.json lookup."""
    acc = accession.replace("-", "")
    return get_text(
        f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/{accession}.txt")
