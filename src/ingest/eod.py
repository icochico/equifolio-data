"""Provider-agnostic EOD ingest.

The product is itself a data vendor, so it must not be locked to any single price
source, and it must track which sources it may legally redistribute. An EodProvider
is a thin adapter (raw fetch + pure parse) plus licensing metadata; `EodScraper`
drives any of them into the same `eod_bars` silver. Pick the vendor with the
`EOD_PROVIDER` env var (or pass one in).

Redistribution reality: no free source licenses US equity EOD for redistribution.
Free adapters (tiingo, stooq) are `redistributable=False` — fine for dev, gated
out of the paid tier. Production points `EOD_PROVIDER` at a licensed feed whose
adapter is registered with `redistributable=True`.
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from src.ingest.base import BaseScraper

if TYPE_CHECKING:
    import polars as pl

_SCHEMA = None  # built lazily to keep polars out of the import path


def _schema():
    global _SCHEMA
    if _SCHEMA is None:
        import polars as pl

        _SCHEMA = {"symbol": pl.Utf8, "dt": pl.Utf8, "open": pl.Float64,
                   "high": pl.Float64, "low": pl.Float64, "close": pl.Float64,
                   "volume": pl.Int64, "adj_close": pl.Float64, "source": pl.Utf8}
    return _SCHEMA


@dataclass(frozen=True)
class EodProvider:
    name: str
    redistributable: bool
    license: str
    #: (symbol, date, full_history) -> raw payload text (written verbatim to bronze)
    fetch_raw: Callable[[str, str, bool], str]
    #: (raw_text, symbol) -> canonical eod rows (full history; caller filters by date)
    parse: Callable[[str, str], list[dict]]
    #: bronze file extension for the raw payload
    ext: str = "txt"
    #: raw_text -> whether its newest session has its final close. A rerun
    #: fetches a stored payload again when this says no; None: always final.
    settled: Callable[[str], bool] | None = None


def _utcnow():
    from datetime import UTC, datetime

    return datetime.now(UTC)


#: A payload stored this long after the latest close stands as it is. Yahoo can
#: serve a closed session with a null close for an hour or more (NVDA, 4.5 h
#: after the close on 3 November 2026); a bar still without one hours later
#: never traded, and refetching ~3,500 such symbols at 05:00 on 5 November got
#: the run rate-limited until 16:00 UTC, holding the load and metrics behind it.
SETTLE_GRACE_SECONDS = 6 * 3600

#: Fetch failures in a row after which a run stops. A throttled symbol spends
#: ~85 s in backoff, so a rate-limited run otherwise holds the one scheduler
#: lane for hours. What it fetched is kept; the next run resumes from there.
MAX_CONSECUTIVE_FAILURES = 25


def latest_close(now):
    """The most recent weekday 16:30 New York at or before `now`, in UTC: the
    close of the latest session a payload can carry (holidays count as
    sessions, which only costs a refetch)."""
    from datetime import UTC, datetime, timedelta
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    day = now.astimezone(ny).date()
    while True:
        close = datetime(day.year, day.month, day.day, 16, 30, tzinfo=ny)
        if day.weekday() < 5 and close <= now:
            return close.astimezone(UTC)
        day -= timedelta(days=1)


def session_date(now) -> str:
    """The New York date of the session a run at `now` prices: what its bronze
    and silver are filed under. Dated by UTC, the 05:00 settle run and any run
    past midnight opened a new folder and fetched all ~18,000 symbols again
    instead of finishing the evening's."""
    from zoneinfo import ZoneInfo

    return latest_close(now).astimezone(ZoneInfo("America/New_York")).date().isoformat()


# --- adapters (delegate to the per-vendor pure fns) -------------------------

def _tiingo_raw(symbol: str, date: str, full_history: bool) -> str:
    from src.ingest.tiingo import _get

    return _get(symbol, date, os.environ.get("TIINGO_API_KEY", ""), full_history)


def _tiingo_parse(text: str, symbol: str) -> list[dict]:
    from src.ingest.tiingo import parse_tiingo_json

    return parse_tiingo_json(json.loads(text), symbol)


def _yahoo_raw(symbol: str, date: str, full_history: bool) -> str:
    from src.ingest.yahoo_eod import fetch_raw

    return fetch_raw(symbol, date, full_history)


def _yahoo_parse(text: str, symbol: str) -> list[dict]:
    from src.ingest.yahoo_eod import parse

    return parse(text, symbol)


def _yahoo_settled(text: str) -> bool:
    from src.ingest.yahoo_eod import settled

    return settled(text)


def _stooq_raw(symbol: str, date: str, full_history: bool) -> str:
    from src.ingest.stooq import BASE, _get

    return _get(f"{BASE}?s={symbol.lower()}.us&i=d")


def _stooq_parse(text: str, symbol: str) -> list[dict]:
    from src.ingest.stooq import parse_stooq_csv

    return parse_stooq_csv(text, symbol)


PROVIDERS: dict[str, EodProvider] = {
    "tiingo": EodProvider("tiingo", False, "Tiingo free tier (non-commercial)",
                          _tiingo_raw, _tiingo_parse, ext="json"),
    "stooq": EodProvider("stooq", False, "Stooq personal-use; endpoint PoW-gated",
                         _stooq_raw, _stooq_parse, ext="csv"),
    # No account needed and it actually works, unlike stooq. Internal serving
    # only: Yahoo grants no redistribution right, so the paid tier must never
    # be backed by this — see redistributable_providers().
    "yahoo": EodProvider("yahoo", False, "Yahoo Finance ToS: no redistribution",
                         _yahoo_raw, _yahoo_parse, ext="json",
                         settled=_yahoo_settled),
}


def _bulk_only(*_args):
    raise NotImplementedError("IEX bars are built a whole session at a time: "
                              "see src/ingest/iex_hist.py")


#: IEX historical data. Not fetched per symbol (one file holds the whole market,
#: so `ingest/iex_hist.py` builds it), but registered here because this registry
#: is what the serving-side gate reads to decide what customers may see.
PROVIDERS["iex"] = EodProvider(
    "iex", True,
    "IEX Historical Data Terms of Use: free, redistribution permitted with attribution "
    "(https://www.iex.io/legal/hist-data-terms)",
    _bulk_only, _bulk_only, ext="csv")


def register_provider(provider: EodProvider) -> EodProvider:
    """Add a feed to the registry. Returns it, so a module can register at import.

    This is the whole of what signing a price licence costs on our side: write
    the two pure functions (`fetch_raw`, `parse`), register the provider with
    `redistributable=True` and the licence name, and point `EOD_PROVIDER` at it.
    Nothing downstream changes — the serving-side gate in `api/licensing.py`
    reads this same registry, so the new source becomes servable to customers
    the moment it is registered, and `license` documents *why* in one place.
    """
    if provider.name in PROVIDERS:
        raise ValueError(f"EOD provider {provider.name!r} is already registered")
    if provider.redistributable and not provider.license.strip():
        # An unnamed licence is how a wrong assumption becomes permanent: the
        # flag is the claim, the string is the evidence for it.
        raise ValueError(
            f"provider {provider.name!r} claims redistribution rights but names "
            "no licence; record the agreement that grants them"
        )
    PROVIDERS[provider.name] = provider
    return provider


#: Price sources that are not fetched from a vendor at all, but derived from
#: filings we already hold. They carry no vendor contract — 13F filings are
#: public domain — so they are redistributable, and the serving-side gate has to
#: know that even though they never pass through `PROVIDERS`.
DERIVED_SOURCES: dict[str, str] = {
    "sec_13f": "SEC 13F filings (public domain); see transform/price_marks.py",
    "sec_nport": "SEC Form N-PORT filings (public domain); month-end marks",
    # The fails-to-deliver files are published by the SEC itself and listed on
    # data.gov as public domain; their PRICE column is the prior day's close.
    # Missing from here, the inventory withheld 328k marks while serving the
    # metrics computed from them as sellable.
    "sec_ftd": "SEC fails-to-deliver data (public domain); prior-day closes",
}


def get_provider(provider: str | EodProvider | None = None) -> EodProvider:
    if isinstance(provider, EodProvider):
        return provider
    name = provider or os.environ.get("EOD_PROVIDER", "tiingo")
    if name not in PROVIDERS:
        raise KeyError(f"unknown EOD provider {name!r}; have {sorted(PROVIDERS)}")
    return PROVIDERS[name]


def redistributable_providers() -> list[str]:
    """Price sources we may legally serve to a customer.

    Includes the derived sources: a price computed from public-domain filings is
    as redistributable as the filings, and omitting them here would withhold the
    only price data the paid tier can currently be built on.
    """
    fetched = (p.name for p in PROVIDERS.values() if p.redistributable)
    return sorted({*fetched, *DERIVED_SOURCES})


class EodScraper(BaseScraper):
    dataset = "eod"

    def __init__(self, symbols: list[str], provider: str | EodProvider | None = None,
                 data_dir=None, full_history: bool = False) -> None:
        super().__init__(data_dir)
        self.provider = get_provider(provider)
        self.source = self.provider.name  # bronze path is per-vendor for provenance
        self.symbols = [s.upper() for s in symbols]
        self.full_history = full_history
        self._date: str | None = None
        #: Symbols `fetch` left with no payload for the session.
        self.missing = 0

    def fetch(self, date: str) -> Path:
        """Fetch every symbol, isolating failures and resuming where it left off.

        Two properties this needs and did not have. It walks ~8,000 symbols at a
        0.4s delay — the better part of an hour against a public endpoint that
        rate-limits — so:

        * One symbol must not end the run. A single raise used to abort all 8,000,
          which is why `ingest:eod` never once completed and `eod_bars` sat 26
          days stale while every price-derived metric stayed empty.
        * A rerun must not start from zero. Bronze is written per symbol, so a
          symbol already stored for this date is skipped: a run interrupted at
          symbol 5,000 resumes there instead of re-fetching 5,000 payloads and
          burning the rate budget that caused the interruption.

        Raises only when NOTHING was fetched and nothing was already present —
        that is a real outage. A partial run is reported and kept.
        """
        self._date = date
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)

        ok = skipped = 0
        failures: list[tuple[str, str]] = []
        cutoff = latest_close(_utcnow()).timestamp()
        in_a_row = 0
        for sym in self.symbols:
            dest = bdir / f"{sym}.{self.provider.ext}"
            # A stored payload is skipped only once its newest bar is final.
            # The 05:00 settle run reruns the evening's date; skipping every
            # file present left 3 November 2026 with a close for 5,143 of
            # ~14,000 symbols, Yahoo having served the rest without one yet.
            # And one fetched before the latest session closed is not that
            # session's: a run that starts after midnight UTC is dated the next
            # day, so the next evening's run found every symbol present.
            # One taken long after the close is final whatever it holds.
            if dest.exists() and dest.stat().st_size > 0 and dest.stat().st_mtime >= cutoff and (
                    dest.stat().st_mtime >= cutoff + SETTLE_GRACE_SECONDS
                    or self.provider.settled is None or self.provider.settled(dest.read_text())):
                skipped += 1
                continue
            try:
                raw = self.provider.fetch_raw(sym, date, self.full_history)
            except Exception as exc:  # noqa: BLE001 - one symbol is not the run
                failures.append((sym, f"{type(exc).__name__}: {exc}"))
                if dest.exists() and dest.stat().st_size > 0:
                    skipped += 1          # the stored payload stands
                in_a_row += 1
                if in_a_row >= MAX_CONSECUTIVE_FAILURES:
                    print(f"[eod] stopping after {in_a_row} failures in a row; "
                          f"the next run resumes at {sym}", flush=True)
                    break
                continue
            in_a_row = 0
            dest.write_text(raw)
            ok += 1

        if failures:
            head = ", ".join(f"{s} ({e[:60]})" for s, e in failures[:5])
            print(f"[eod] {len(failures)} of {len(self.symbols)} symbols failed; "
                  f"first: {head}", flush=True)
        self.missing = len(self.symbols) - ok - skipped
        print(f"[eod] {ok} fetched, {skipped} already present, {len(failures)} failed",
              flush=True)
        if ok == 0 and skipped == 0:
            raise RuntimeError(
                f"eod fetch got nothing for {date}: {len(failures)} symbols all failed"
            )
        return bdir

    def unfinished(self, as_of: str, days: int = 5) -> list[str]:
        """Earlier days fetched into bronze but never written to silver.

        A run is dated by the day it starts, so one cut short (the scheduler
        restarted at 23:40 UTC on 2 November 2026, an hour into that evening's
        fetch) was never parsed, and the next run wrote the following day
        instead: 2 November had no bar for FN or ~9,000 other symbols. Its
        bronze held them. Oldest first, `as_of` itself excluded.
        """
        from datetime import date, timedelta

        anchor = date.fromisoformat(as_of)
        out = []
        for n in range(days, 0, -1):
            d = (anchor - timedelta(days=n)).isoformat()
            if self.bronze_dir(d).is_dir() and not self.silver_path(d).exists():
                out.append(d)
        return out

    def parse(self, bronze_dir: Path) -> "pl.DataFrame":
        import polars as pl

        rows: list[dict] = []
        for f in sorted(bronze_dir.glob(f"*.{self.provider.ext}")):
            # KEEP the whole fetched window, not just `as_of`.
            #
            # The fetch deliberately asks for a trailing window so "a market
            # holiday or a late correction would otherwise leave a permanent
            # hole" — and then this discarded every bar but one, which defeated
            # it one step later. The job failed for 26 days and every one of
            # those sessions was downloaded and thrown away; eod_bars ended up
            # with a hole from 2026-08-14 to 2026-09-09 and the daily metrics
            # stopped dead at the near edge of it.
            #
            # Re-inserting a day already held is free: eod_bars is a
            # ReplacingMergeTree keyed on (symbol, dt), so a run now heals any
            # gap shorter than the window instead of only adding today.
            rows += self.provider.parse(f.read_text(), f.stem)
        return pl.DataFrame(rows, schema=_schema())
