"""Shared SEC EDGAR helpers: submissions index + document URLs.

All SEC HTTP goes through `_get`, which enforces SEC's fair-access policy — a
descriptive User-Agent, a process-global throttle (≤ ~10 req/s), and retry with
exponential backoff on transient failures (429/403/5xx/timeouts, honoring
`Retry-After`). This keeps market-wide ownership + universe runs from being
rate-limited or IP-blocked. Stdlib only.
"""
from __future__ import annotations

import json
import os
import random
import threading
import time
import urllib.error
import urllib.request

UA = os.environ.get("SEC_USER_AGENT", "findata/0.1 (contact: dev@example.com)")

# SEC asks for <= 10 requests/second. Default ~9/s leaves headroom.
_MIN_INTERVAL = float(os.environ.get("SEC_MIN_INTERVAL", "0.11"))
_MAX_RETRIES = int(os.environ.get("SEC_MAX_RETRIES", "4"))
_RETRY_STATUS = {403, 429, 500, 502, 503, 504}

_lock = threading.Lock()
_last_request = 0.0


def _throttle() -> None:
    """Block until at least _MIN_INTERVAL has passed since the last request
    (process-global, so the whole run shares one SEC budget)."""
    global _last_request
    with _lock:
        wait = _MIN_INTERVAL - (time.monotonic() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()


def _backoff(attempt: int) -> float:
    """Exponential backoff with jitter: 0.5, 1, 2, 4 s (+/- jitter), capped."""
    return min(0.5 * (2 ** attempt), 8.0) + random.uniform(0, 0.25)


def _retry_delay(err: urllib.error.HTTPError, attempt: int) -> float:
    ra = err.headers.get("Retry-After") if err.headers else None
    if ra and ra.strip().isdigit():
        return float(ra)
    return _backoff(attempt)


def _get(url: str) -> bytes:
    ua = os.environ.get("SEC_USER_AGENT", UA)
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    for attempt in range(_MAX_RETRIES + 1):
        _throttle()
        try:
            with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 (trusted host)
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in _RETRY_STATUS and attempt < _MAX_RETRIES:
                time.sleep(_retry_delay(e, attempt))
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            if attempt < _MAX_RETRIES:
                time.sleep(_backoff(attempt))
                continue
            raise
    raise RuntimeError("unreachable")  # pragma: no cover


def submissions(cik: str) -> dict:
    return json.loads(_get(f"https://data.sec.gov/submissions/CIK{cik.zfill(10)}.json"))


def recent_filings(cik: str, form: str, limit: int = 10) -> list[dict]:
    """Recent filings of `form` (e.g. '4', '13F-HR'), newest first."""
    r = submissions(cik).get("filings", {}).get("recent", {})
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


def full_submission(cik: str, accession: str) -> str:
    """The complete SGML submission (`{accession}.txt`) for a filing — one request
    that carries every document, so accession-driven ingest needs no submissions.json
    or index.json lookup."""
    acc = accession.replace("-", "")
    return get_text(
        f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/{accession}.txt")
