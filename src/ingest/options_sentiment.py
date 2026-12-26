"""Per-stock options sentiment from CBOE delayed quotes.

Put/call ratios and implied-volatility aggregates, one row per symbol per day.
These are the sentiment inputs that CANNOT be reconstructed later: price-derived
measures (RSI, realised volatility, 52-week position) can be recomputed for any
past date from `eod_bars`, but an option chain is a snapshot. A day not captured
is gone, which is why this exists before anything is built on top of it.

Ended: Cboe has answered 403 since 18 November 2026. It does not want automated
requests, so the job is no longer scheduled; do not get around the refusal. The
rows captured from 9 September to then stay in `options_sentiment`.

Licensing: CBOE's delayed feed is vendor data, display-use only. The rows here
are aggregates rather than the chain itself, but that does not make them
redistributable — they are `redistributable=False` like `eod`.

Storage: bronze keeps the computed SUMMARY, not the raw chain. A chain is ~1.5MB
per symbol per day and yields eight numbers; retaining it for 500 symbols would
cost ~270GB a year to serve a few hundred KB of signal, days after this project
reclaimed 86GB of exactly that kind of waste. The summary records the payload's
byte size and contract count so a thin day is still identifiable after the fact.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

from src.ingest.base import BaseScraper

BASE = "https://cdn.cboe.com/api/global/delayed_quotes/options/"
UA = "Mozilla/5.0 (compatible; findata/0.1; +options-sentiment)"

#: CBOE publishes no documented limit; this is deliberately conservative.
REQUEST_DELAY_SECONDS = 0.6
_MAX_ATTEMPTS = 3

#: Failures in a row after which a run stops: the source is down or refusing
#: us, and asking for the other names only holds the scheduler's lane.
MAX_CONSECUTIVE_FAILURES = 10

#: How near the money a contract must be to count as "at the money", as a
#: fraction of spot. Wide enough that a $5 stock and a $500 stock both find
#: contracts, narrow enough that the IV still describes the money.
ATM_BAND = 0.05


def _get(symbol: str) -> str:
    url = f"{BASE}{symbol.upper()}.json"
    last: Exception | None = None
    for attempt in range(_MAX_ATTEMPTS):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read().decode("utf-8", "replace")
            time.sleep(REQUEST_DELAY_SECONDS)
            return body
        except urllib.error.HTTPError as e:
            # 404 means the symbol has no listed options — a fact about the
            # company, not a transient failure, so it is not retried.
            if e.code == 404:
                return ""
            if e.code in (401, 403):
                raise  # refused, not flaky: a second try gets the same answer
            last = e
        except Exception as e:  # noqa: BLE001 - network flakiness is expected
            last = e
        time.sleep(2.0 * (attempt + 1))
    raise last if last else RuntimeError(f"cboe fetch failed for {symbol}")


def is_put(occ: str) -> bool:
    """OCC symbol: root + YYMMDD + C|P + 8-digit strike. Pure."""
    return len(occ) >= 16 and occ[-9] == "P"


def summarize(payload: str, symbol: str, dt: str) -> dict | None:
    """Chain payload -> one sentiment row. Pure, so it is fixture-testable.

    Returns None when the payload carries no usable chain: a symbol with no
    listed options, or a response whose contracts all lack volume and open
    interest. An empty chain is absence, not a put/call ratio of zero.
    """
    try:
        data = (json.loads(payload) or {}).get("data") or {}
    except ValueError:
        return None
    options = data.get("options") or []
    spot = data.get("current_price") or data.get("close")
    if not options or not spot or spot <= 0:
        return None

    puts = [o for o in options if is_put(o.get("option", ""))]
    calls = [o for o in options if not is_put(o.get("option", ""))]
    if not puts or not calls:
        return None

    def total(rows: list[dict], field: str) -> float:
        return float(sum(r.get(field) or 0 for r in rows))

    put_vol, call_vol = total(puts, "volume"), total(calls, "volume")
    put_oi, call_oi = total(puts, "open_interest"), total(calls, "open_interest")

    def ivs(rows: list[dict], atm_only: bool) -> list[float]:
        out = []
        for r in rows:
            iv = r.get("iv") or 0
            if iv <= 0:
                continue
            if atm_only:
                strike = _strike(r.get("option", ""))
                if strike is None or abs(strike - spot) / spot > ATM_BAND:
                    continue
            out.append(float(iv))
        return out

    atm_put, atm_call = ivs(puts, True), ivs(calls, True)
    all_put, all_call = ivs(puts, False), ivs(calls, False)

    med = lambda xs: float(median(xs)) if xs else None  # noqa: E731

    iv_atm_put, iv_atm_call = med(atm_put), med(atm_call)
    # Put IV above call IV at the same moneyness is the market paying up for
    # downside protection — the clearest per-stock read of fear there is.
    skew = (iv_atm_put - iv_atm_call) if (iv_atm_put and iv_atm_call) else None

    return {
        "symbol": symbol.upper(),
        "dt": dt,
        "spot": float(spot),
        # Ratios are None rather than 0 when the denominator is empty: "no calls
        # traded" is not the same as "no puts traded relative to calls".
        "put_call_volume": (put_vol / call_vol) if call_vol > 0 else None,
        "put_call_oi": (put_oi / call_oi) if call_oi > 0 else None,
        "put_volume": put_vol,
        "call_volume": call_vol,
        "put_open_interest": put_oi,
        "call_open_interest": call_oi,
        "iv_atm_put": iv_atm_put,
        "iv_atm_call": iv_atm_call,
        "iv_median_put": med(all_put),
        "iv_median_call": med(all_call),
        "iv_skew": skew,
        "contracts": len(options),
        "payload_bytes": len(payload),
        "source": "cboe",
    }


def _strike(occ: str) -> float | None:
    """Strike from an OCC symbol's trailing 8 digits, in thousandths. Pure."""
    if len(occ) < 16 or not occ[-8:].isdigit():
        return None
    return int(occ[-8:]) / 1000.0


class OptionsSentimentScraper(BaseScraper):
    source = "cboe"
    dataset = "options_sentiment"

    def __init__(self, symbols: list[str], data_dir=None) -> None:
        super().__init__(data_dir)
        self.symbols = [s.upper() for s in symbols]

    def fetch(self, date: str) -> Path:
        """One summary file per symbol, resumable and failure-isolated.

        Same two properties `ingest:eod` needed and lacked: one symbol must not
        end the run, and a rerun must skip what it already has.
        """
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        ok = skipped = no_options = 0
        failures: list[str] = []
        in_a_row = 0

        for sym in self.symbols:
            dest = bdir / f"{sym}.json"
            if dest.exists() and dest.stat().st_size > 0:
                skipped += 1
                continue
            try:
                payload = _get(sym)
            except Exception as exc:  # noqa: BLE001 - one symbol is not the run
                failures.append(f"{sym}: {type(exc).__name__}: {exc}")
                in_a_row += 1
                if in_a_row >= MAX_CONSECUTIVE_FAILURES:
                    print(f"[options_sentiment] stopping after {in_a_row} failures in a row",
                          flush=True)
                    break
                continue
            in_a_row = 0
            row = summarize(payload, sym, date) if payload else None
            if row is None:
                no_options += 1
                continue
            dest.write_text(json.dumps(row))
            ok += 1

        print(f"[options_sentiment] {ok} summarised, {skipped} already present, "
              f"{no_options} without a usable chain, {len(failures)} failed", flush=True)
        if failures:
            print(f"[options_sentiment] first failures: {failures[:5]}", flush=True)
        if ok == 0 and skipped == 0:
            why = f"; {failures[-1]}" if failures else ""
            raise RuntimeError(f"options sentiment got nothing for {date}{why}")
        return bdir

    def parse(self, bronze_dir: Path) -> "pl.DataFrame":  # noqa: F821
        import polars as pl

        rows = [json.loads(f.read_text()) for f in sorted(bronze_dir.glob("*.json"))]
        return pl.DataFrame(rows, schema=_schema())


def _schema() -> dict:
    import polars as pl

    return {
        "symbol": pl.Utf8, "dt": pl.Utf8, "spot": pl.Float64,
        "put_call_volume": pl.Float64, "put_call_oi": pl.Float64,
        "put_volume": pl.Float64, "call_volume": pl.Float64,
        "put_open_interest": pl.Float64, "call_open_interest": pl.Float64,
        "iv_atm_put": pl.Float64, "iv_atm_call": pl.Float64,
        "iv_median_put": pl.Float64, "iv_median_call": pl.Float64,
        "iv_skew": pl.Float64, "contracts": pl.Int64,
        "payload_bytes": pl.Int64, "source": pl.Utf8,
    }


def today() -> str:
    return datetime.now(UTC).date().isoformat()
