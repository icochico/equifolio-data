"""IEX historical data (HIST) -> daily IEX-only bars, a resellable price source.

IEX publishes its full market-data feeds free of charge, the day after each
session, and permits redistribution provided IEX is credited:

    "Data provided for free by IEX. By accessing or using IEX Historical Data,
     you agree to the IEX Historical Data Terms of Use."
    (https://www.iex.io/legal/hist-data-terms)

That makes it the one free daily price we may sell. Two limits, both shown to
anyone reading the data:

- **IEX-only.** The bars are built from trades executed on IEX, not the
  consolidated tape, so the close is IEX's last regular-session round-lot
  trade (or its official closing price for securities IEX lists), not the
  primary listing's official close. Usually within cents for liquid names; a
  thinly traded stock may have no IEX trade at all on a given day.
- **Twelve months back.** IEX keeps the last year of files online.

A day's TOPS file is ~10 GB compressed and over a billion messages, almost all
quotes. It is streamed straight from IEX through `iex-hist-bars` (tools/iex-hist,
Rust), which keeps only trade reports; the pcap is never written to disk. What
bronze keeps is the listing IEX returned and the bars as computed, so a day can
be reloaded without downloading it again.

    python -m src.ingest.iex_hist 2026-10-07              # one session
    python -m src.ingest.iex_hist backfill 2026-09-01 2026-10-07
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import httpx

LIST_URL = "https://iextrading.com/api/1.0/hist?date={yyyymmdd}"
FEED = "TOPS"
SOURCE = "iex"
DATASET = "eod_iex"
LICENSE = "IEX Historical Data Terms of Use (free; redistribution with attribution)"
ATTRIBUTION = ("Data provided for free by IEX. By accessing or using IEX Historical Data, "
               "you agree to the IEX Historical Data Terms of Use.")
ATTRIBUTION_URL = "https://www.iex.io/legal/hist-data-terms"

#: IEX's test securities, which trade on its systems but are not securities.
TEST_SYMBOLS = {"ZIEXT", "ZXIET", "ZVZZT", "ZWZZT", "ZBZX", "ZTEST", "ZJZZT", "ZXZZT"}


def _bin() -> str:
    return os.environ.get("IEX_HIST_BARS_BIN") or shutil.which("iex-hist-bars") or "iex-hist-bars"


def list_files(day: str) -> list[dict]:
    """IEX's file listing for one session; empty for a day IEX did not trade.

    The catalog has answered a bare nginx 403 since 14 November 2026 while the
    files it linked stay public in IEX's storage bucket, so a forbidden catalog
    falls back to the session's TOPS file at its stored address."""
    r = httpx.get(LIST_URL.format(yyyymmdd=day.replace("-", "")), timeout=30)
    if r.status_code == 403:
        return _stored_file(day)
    r.raise_for_status()
    body = r.json()
    return body if isinstance(body, list) else []


STORED_URL = "https://storage.googleapis.com/iex/data/feeds/{d}/{d}_IEXTP1_TOPS1.6.pcap.gz"


def _stored_file(day: str) -> list[dict]:
    """The listing entry for `day`'s TOPS 1.6 file, sized by a one-byte read;
    empty when the bucket has no file for the day.

    The bucket cannot be listed, so a missing object answers 403 like a
    forbidden one: a weekend, a holiday, a session not yet published, or one
    older than the week or so the bucket keeps (on 24 November 2026 it held
    the 17th to the 23rd). `missing_sessions` asks daily for the last week, so
    a session is fetched while it is still there."""
    d = day.replace("-", "")
    link = STORED_URL.format(d=d)
    r = httpx.get(link, headers={"Range": "bytes=0-0"}, timeout=30, follow_redirects=True)
    if r.status_code in (403, 404):
        return []
    r.raise_for_status()
    size = int(r.headers["content-range"].rsplit("/", 1)[1])
    return [{"feed": FEED, "version": "1.6", "protocol": "IEXTP1", "date": d,
             "link": link, "size": size, "source": "direct"}]


def our_symbol(iex_symbol: str) -> str:
    """IEX writes share classes with a dot (BRK.B); the platform uses a dash."""
    return iex_symbol.strip().replace(".", "-")


def parse_bars(csv_text: str, day: str) -> list[dict]:
    """The tool's CSV -> eod_bars_iex rows. Prices are as traded: IEX bars are not
    split-adjusted, so adj_close is the close."""
    import csv

    rows = []
    for rec in csv.DictReader(io.StringIO(csv_text)):
        sym = rec["symbol"].strip()
        if not sym or sym in TEST_SYMBOLS:
            continue
        close = float(rec["close"])
        rows.append({"symbol": our_symbol(sym), "dt": day, "open": float(rec["open"]),
                     "high": float(rec["high"]), "low": float(rec["low"]), "close": close,
                     "volume": int(rec["volume"]), "adj_close": close, "source": SOURCE})
    return rows


#: How many resumes in a row may fail to move the download before the day
#: fails. A resume that received bytes resets the count: on 25 November 2026
#: the bucket cut the stream every 10-30 MB, and five resumes in all failed
#: every 13-24 GB session although each one progressed.
RESUME_ATTEMPTS = 5


def stream_bars(link: str, size: int | None, stderr_path: str | None = None) -> str:
    """Download one TOPS file and run it through the bar builder as it arrives.

    A dropped connection is resumed with an HTTP range request from the byte
    where it stopped, feeding the same process, so the gzip stream continues
    unbroken: the first full-day test lost its last minutes to a drop 35
    minutes in. A download that still ends early is refused, not stored: the
    tool exits 2 on a truncated stream, and the byte count is checked against
    IEX's listing.
    """
    err_file = open(stderr_path, "w") if stderr_path else subprocess.PIPE
    proc = subprocess.Popen([_bin()], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=err_file)
    received = 0
    try:
        stalls = 0
        while True:
            headers = {"Range": f"bytes={received}-"} if received else {}
            before = received
            try:
                with httpx.stream("GET", link, headers=headers, follow_redirects=True,
                                  timeout=httpx.Timeout(300, connect=30)) as r:
                    r.raise_for_status()
                    if received and r.status_code != 206:
                        raise RuntimeError("server ignored the resume range request")
                    for chunk in r.iter_bytes(chunk_size=8 << 20):
                        proc.stdin.write(chunk)
                        received += len(chunk)
                if size is None or received >= size:
                    break
                # Ended cleanly but short: resumed like a drop, and a stream
                # that stops moving ends the loop for the size check below.
                stalls = 0 if received > before else stalls + 1
                if stalls > RESUME_ATTEMPTS:
                    break
            except (httpx.TransportError, httpx.RemoteProtocolError) as e:
                stalls = 0 if received > before else stalls + 1
                if stalls > RESUME_ATTEMPTS:
                    raise
                if stalls:
                    time.sleep(min(60, 2 ** stalls))
                print(f"[iex] download dropped at {received} bytes ({e}); resuming",
                      file=sys.stderr, flush=True)
        proc.stdin.close()
        out = proc.stdout.read().decode()
        code = proc.wait()
        err = "" if stderr_path else proc.stderr.read().decode()
    except BaseException:
        proc.kill()
        raise
    finally:
        if stderr_path:
            err_file.close()
    if code != 0:
        raise RuntimeError(f"iex-hist-bars exited {code}: {err.strip()[:500]}")
    if size and received != size:
        raise RuntimeError(f"TOPS download incomplete: {received} of {size} bytes")
    return out


def ingest_day(day: str, data_dir: str | None = None) -> int:
    """Build, archive and write one session's IEX bars to silver. Returns rows;
    0 when IEX has no file for the day (weekend, holiday, not yet published)."""
    import polars as pl

    from src.ingest.eod import _schema

    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    files = [f for f in list_files(day) if f.get("feed") == FEED]
    if not files:
        return 0
    f = files[0]
    csv_text = stream_bars(f["link"], int(f["size"]) if f.get("size") else None)
    rows = parse_bars(csv_text, day)

    bronze = root / "bronze" / "iex" / "hist" / f"dt={day}"
    bronze.mkdir(parents=True, exist_ok=True)
    (bronze / "listing.json").write_text(json.dumps(files))
    (bronze / "bars.csv").write_text(csv_text)

    out = root / "silver" / DATASET / f"dt={day}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    pl.DataFrame(rows, schema=_schema()).write_parquet(tmp)
    tmp.replace(out)
    return len(rows)


def ingest_and_load(day: str, client=None) -> int:
    """`ingest_day`, then load the partition into eod_bars_iex."""
    n = ingest_day(day)
    if n:
        from src.load import clickhouse

        if client is None:
            from src.cli import _ch_client
            client = _ch_client()
        clickhouse.load(client, DATASET, day)
    return n


def previous_session(today: date) -> str:
    """The most recent weekday before `today`. Holidays simply find no file."""
    d = today - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.isoformat()


def missing_sessions(today: date, have: set[str], days: int = 7) -> list[str]:
    """Weekdays of the last `days` before `today` with no silver partition,
    oldest first. Pure.

    The job used to fetch only the previous session, so a day it did not run
    on was never fetched: on 16 October 2026 the scheduler restarted and its
    catch-up asked for the 15th, and 14 October's bars were missing for every
    symbol, the fair value's resellable price a session further behind."""
    out = []
    for n in range(days, 0, -1):
        d = today - timedelta(days=n)
        if d.weekday() < 5 and d.isoformat() not in have:
            out.append(d.isoformat())
    return out


def load_unloaded(today: date, client=None, data_dir: str | None = None, days: int = 7) -> int:
    """Load the recent sessions written to silver but never loaded. Returns rows.

    A day counts as ingested once its silver is written (`ingested`), so a
    load that failed after the write was never tried again by this job."""
    from src.load import clickhouse

    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    since = (today - timedelta(days=days)).isoformat()
    todo = []
    for p in sorted((root / "silver" / DATASET).glob("dt=*/data.parquet")):
        day = p.parent.name.removeprefix("dt=")
        marker = Path(clickhouse.loaded_marker(str(p)))
        if day >= since and not (marker.exists() and marker.stat().st_mtime >= p.stat().st_mtime):
            todo.append(day)
    if todo and client is None:
        from src.cli import _ch_client
        client = _ch_client()
    return sum(clickhouse.load(client, DATASET, day, data_dir=str(root), skip_loaded=True)
               for day in todo)


def ingested(data_dir: str | None = None) -> set[str]:  # pragma: no cover - filesystem
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    return {p.parent.name.removeprefix("dt=")
            for p in (root / "silver" / DATASET).glob("dt=*/data.parquet")}


def backfill(start: str, end: str) -> dict[str, int]:
    out: dict[str, int] = {}
    d, last = date.fromisoformat(start), date.fromisoformat(end)
    while d <= last:
        if d.weekday() < 5:
            day = d.isoformat()
            try:
                out[day] = ingest_and_load(day)
            except Exception as e:  # noqa: BLE001 - one day must not stop the rest
                print(f"[iex] {day}: {e}", file=sys.stderr, flush=True)
                out[day] = -1
            print(f"[iex] {day}: {out[day]} bars", flush=True)
        d += timedelta(days=1)
    return out


if __name__ == "__main__":  # pragma: no cover
    if len(sys.argv) >= 4 and sys.argv[1] == "backfill":
        backfill(sys.argv[2], sys.argv[3])
    else:
        day = sys.argv[1] if len(sys.argv) > 1 else previous_session(date.today())
        print(f"[iex] {day}: {ingest_and_load(day)} bars")
