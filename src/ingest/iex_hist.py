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
    the 17th to the 23rd). `missing_sessions` asks daily for the last ten days, so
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


def download_path(link: str) -> Path:
    """Where `link` is fetched to: one file per session, so a run that stops
    (a restart, a laptop asleep) leaves a part the next run resumes."""
    root = os.environ.get("IEX_DOWNLOAD_DIR") or os.path.join(
        os.environ.get("DATA_DIR", "./data"), "tmp", "iex")
    return Path(root) / link.rsplit("/", 1)[-1].split("?", 1)[0]


def download(link: str, size: int | None, path: Path) -> int:
    """Fetch `link` to `path`, resuming from the bytes already there. Returns
    the file's size.

    Only resumes that receive nothing count against RESUME_ATTEMPTS (in a
    row): on 25 November 2026 the bucket cut the stream every 10-30 MB, and a
    fixed number of resumes failed every 13-24 GB session although each one
    progressed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    stalls = 0
    with open(path, "ab") as out:
        while True:
            have = out.tell()
            if size is not None and have >= size:
                return have
            headers = {"Range": f"bytes={have}-"} if have else {}
            try:
                with httpx.stream("GET", link, headers=headers, follow_redirects=True,
                                  timeout=httpx.Timeout(300, connect=30)) as r:
                    r.raise_for_status()
                    if have and r.status_code != 206:
                        raise RuntimeError("server ignored the resume range request")
                    for chunk in r.iter_bytes(chunk_size=1 << 20):
                        out.write(chunk)
                out.flush()
                if size is None:
                    return out.tell()
                if out.tell() >= size:
                    continue
                # Ended cleanly but short: resumed like a drop.
                stalls = 0 if out.tell() > have else stalls + 1
                if stalls > RESUME_ATTEMPTS:
                    return out.tell()
            except (httpx.TransportError, httpx.RemoteProtocolError) as e:
                out.flush()
                stalls = 0 if out.tell() > have else stalls + 1
                if stalls > RESUME_ATTEMPTS:
                    raise
                if stalls:
                    time.sleep(min(60, 2 ** stalls))
                print(f"[iex] download dropped at {out.tell()} bytes ({e}); resuming",
                      file=sys.stderr, flush=True)


def stream_bars(link: str, size: int | None, stderr_path: str | None = None) -> str:
    """Download one TOPS file and run it through the bar builder.

    The file is fetched to disk first (`download`): streamed straight into the
    builder, which reads more slowly than the bucket sends, the connection
    idled and was cut every few megabytes. A download that still ends short is
    refused, not stored, and the builder exits 2 on a truncated stream. The
    file is removed once its bars are built."""
    path = download_path(link)
    received = download(link, size, path)
    if size and received != size:
        raise RuntimeError(f"TOPS download incomplete: {received} of {size} bytes")
    err_file = open(stderr_path, "w") if stderr_path else subprocess.PIPE
    try:
        with open(path, "rb") as src:
            proc = subprocess.run([_bin()], stdin=src, stdout=subprocess.PIPE,
                                  stderr=err_file, check=False)
    finally:
        if stderr_path:
            err_file.close()
    if proc.returncode != 0:
        err = "" if stderr_path else proc.stderr.decode()
        raise RuntimeError(f"iex-hist-bars exited {proc.returncode}: {err.strip()[:500]}")
    path.unlink()
    return proc.stdout.decode()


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


#: How far back the catch-up looks. IEX's bucket keeps a session for about a
#: week, but not to the day: on 3 December 2026 it still held 25 November,
#: which a seven-day window had already passed, so that session was never
#: fetched. Ten days asks for every session the bucket may still hold; an
#: older one simply answers 403 and is skipped.
CATCH_UP_DAYS = 10


def missing_sessions(today: date, have: set[str], days: int = CATCH_UP_DAYS) -> list[str]:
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


def load_unloaded(today: date, client=None, data_dir: str | None = None,
                  days: int = CATCH_UP_DAYS) -> int:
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
