"""Company profile: sector, industry, exchange and fiscal year-end from SEC.

The dashboard needs a sector/industry for every symbol (grouping, peer sets,
sector screens) and currently buys it from a third party. EDGAR gives it away:
`https://data.sec.gov/submissions/CIK##########.json` carries `sic`,
`sicDescription`, `exchanges` and `fiscalYearEnd` for every filer, free and
without a key.

SIC is the SEC's own classification, not GICS. It is coarser than a vendor
sector and it is what the filer self-reported, which is exactly its virtue: it
is auditable and it never disagrees with the filings the rest of this pipeline
is built from. `sector_for_sic` maps the numeric range onto a small set of broad
sectors so the dashboard has something to group by; `industry` keeps the SEC's
own wording rather than inventing a taxonomy.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.ingest import sec, sic_overrides
from src.ingest.base import BaseScraper

if TYPE_CHECKING:
    import polars as pl

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"

#: SIC major-group ranges -> broad sector. Ranges are the SEC's own division
#: boundaries; anything outside them is left "Unknown" rather than guessed,
#: because a wrong sector silently corrupts every sector-level comparison.
_SIC_SECTORS: tuple[tuple[int, int, str], ...] = (
    (100, 999, "Agriculture"),
    (1000, 1499, "Mining & Energy"),
    (1500, 1799, "Construction"),
    (2000, 3999, "Manufacturing"),
    (4000, 4899, "Transportation & Communications"),
    (4900, 4999, "Utilities"),
    (5000, 5199, "Wholesale Trade"),
    (5200, 5999, "Retail Trade"),
    (6000, 6799, "Finance & Real Estate"),
    (7000, 8999, "Services"),
    (9100, 9999, "Public Administration"),
)

#: Technology hides inside the SIC ranges above (computers are "Manufacturing",
#: software is "Services"), which is useless for a dashboard whose universe is
#: mostly tech. These specific major groups are promoted to Technology.
_TECH_SICS: frozenset[int] = frozenset({
    3570, 3571, 3572, 3575, 3576, 3577, 3578, 3579,   # computers & peripherals
    3661, 3663, 3669, 3670, 3672, 3674, 3675, 3677, 3678, 3679,  # comms & semis
    7370, 7371, 7372, 7373, 7374, 7375, 7376, 7377, 7378, 7379,  # software & IT
    7389,                                              # services-NEC (fintech)
})

SILVER_COLUMNS = (
    "symbol", "cik", "name", "sic", "industry", "sector", "exchange",
    "fiscal_year_end", "hq_city", "hq_state", "hq_street", "hq_zip", "phone",
    "state_of_incorporation", "entity_type", "fetched_at",
)


@dataclass(frozen=True)
class Profile:
    symbol: str
    cik: int
    name: str
    sic: str
    industry: str
    sector: str
    exchange: str
    fiscal_year_end: str
    #: Business address as filed. The dashboard buys "headquarters" from a
    #: vendor; the company states it on every filing cover page and the SEC
    #: serves it structured.
    hq_city: str = ""
    hq_state: str = ""
    hq_street: str = ""
    hq_zip: str = ""
    phone: str = ""
    state_of_incorporation: str = ""
    entity_type: str = ""

    def to_dict(self, fetched_at: str) -> dict:
        return {
            "symbol": self.symbol, "cik": self.cik, "name": self.name,
            "sic": self.sic, "industry": self.industry, "sector": self.sector,
            "exchange": self.exchange, "fiscal_year_end": self.fiscal_year_end,
            "hq_city": self.hq_city, "hq_state": self.hq_state,
            "hq_street": self.hq_street, "hq_zip": self.hq_zip,
            "phone": self.phone,
            "state_of_incorporation": self.state_of_incorporation,
            "entity_type": self.entity_type,
            "fetched_at": fetched_at,
        }


def sector_for_sic(sic: str | int | None) -> str:
    """Broad sector for a SIC code, or "Unknown" when it cannot be classified.

    Never guesses: an unmapped or missing code stays Unknown, because a wrong
    sector is worse than an absent one — it quietly changes every sector
    aggregate that uses it.
    """
    try:
        code = int(str(sic).strip())
    except (TypeError, ValueError):
        return "Unknown"
    if code in _TECH_SICS:
        return "Technology"
    for low, high, sector in _SIC_SECTORS:
        if low <= code <= high:
            return sector
    return "Unknown"


def parse_submission(doc: dict, symbol: str = "") -> Profile | None:
    """Submissions JSON -> Profile. Pure, so it is testable without network."""
    if not doc:
        return None
    tickers = [t for t in (doc.get("tickers") or []) if t]
    ticker = (symbol or (tickers[0] if tickers else "")).upper()
    if not ticker:
        return None
    exchanges = [e for e in (doc.get("exchanges") or []) if e]
    sic = str(doc.get("sic") or "").strip()
    # `addresses.business` is the registrant's own address. The mailing address
    # is often a law firm or agent, so it is not a fallback for "where is this
    # company" — an absent business address stays absent.
    business = (doc.get("addresses") or {}).get("business") or {}

    def field(key: str) -> str:
        return str(business.get(key) or "").strip()

    cik = int(doc.get("cik") or 0)
    # The SEC's own wording, not a taxonomy of our invention -- except for the
    # listed filers whose SIC says lender and whose business is not lending
    # (sic_overrides.yaml); their SIC is still served as filed.
    override = sic_overrides.override_for(cik)
    return Profile(
        symbol=ticker,
        cik=cik,
        name=(doc.get("name") or "").strip(),
        sic=sic,
        industry=override.industry if override else (doc.get("sicDescription") or "").strip(),
        sector=override.sector if override else sector_for_sic(sic),
        exchange=(exchanges[0] if exchanges else ""),
        fiscal_year_end=(doc.get("fiscalYearEnd") or "").strip(),
        hq_city=field("city"),
        # An EDGAR state-or-country code. A US address carries it in
        # `stateOrCountry`; a foreign one leaves that null and files the code in
        # `countryCode` (Nebius: P7, Netherlands) — reading only the first left
        # every foreign filer without a country.
        hq_state=field("stateOrCountry") or field("countryCode"),
        hq_street=" ".join(x for x in (field("street1"), field("street2")) if x),
        hq_zip=field("zipCode"),
        phone=str(doc.get("phone") or "").strip(),
        state_of_incorporation=str(doc.get("stateOfIncorporation") or "").strip(),
        entity_type=str(doc.get("entityType") or "").strip(),
    )


def to_profile(universe: list[dict], have: set[str], full: bool = False) -> dict[str, int]:
    """{ticker: cik} of the symbol master to fetch: those with no profile yet,
    or every one on a full refresh. Profiles were built by hand and last
    refreshed on 18 September 2026; every company listed since had none, and
    the symbol list the dashboard searches is drawn from them."""
    out: dict[str, int] = {}
    for r in universe:
        t, c = (r.get("ticker") or "").upper(), int(r.get("cik") or 0)
        if t and c and (full or t not in have):
            out[t] = c
    return out


class CompanyProfileScraper(BaseScraper):
    """One submissions document per CIK -> one profile row per symbol."""

    source = "sec"
    dataset = "company_profiles"

    def __init__(self, symbols: dict[str, int] | None = None, data_dir=None) -> None:
        super().__init__(data_dir)
        #: {ticker: cik}; defaults to the whole symbol master.
        self.symbols = symbols

    def _load_symbols(self) -> dict[str, int]:
        if self.symbols is not None:
            return self.symbols
        from src.ingest.symbols import fetch_symbols

        return {r["ticker"].upper(): int(r["cik"])
                for r in fetch_symbols() if r.get("ticker") and r.get("cik")}

    def fetch(self, date: str):
        from pathlib import Path

        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        errors = 0
        for ticker, cik in sorted(self._load_symbols().items()):
            out = bdir / f"{ticker}.json"
            if out.exists():           # idempotent: a re-run resumes, not refetches
                continue
            try:
                raw = sec.get_text(SUBMISSIONS_URL.format(cik=cik))
            except Exception:
                errors += 1
                continue
            # Submissions carry a long filing history we do not need; keeping
            # only the profile fields turns ~2 MB per company into well under a
            # kilobyte, which is the difference between a 14 GB bronze and a few
            # megabytes. The address block is small and is the whole point of
            # the "headquarters" field, so it is kept.
            try:
                doc = json.loads(raw)
            except ValueError:
                errors += 1
                continue
            out.write_text(json.dumps({k: doc.get(k) for k in (
                "cik", "name", "sic", "sicDescription", "exchanges", "tickers",
                "fiscalYearEnd", "addresses", "phone", "stateOfIncorporation",
                "entityType")}))
        self.fetch_errors = errors
        return Path(bdir)

    def parse(self, bronze_dir) -> "pl.DataFrame":
        from datetime import UTC, datetime

        import polars as pl

        ts = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
        rows = []
        for f in sorted(bronze_dir.glob("*.json")):
            try:
                doc = json.loads(f.read_text())
            except ValueError:
                continue
            profile = parse_submission(doc, symbol=f.stem)
            if profile:
                rows.append(profile.to_dict(ts))
        schema = {
            "symbol": pl.Utf8, "cik": pl.Int64, "name": pl.Utf8, "sic": pl.Utf8,
            "industry": pl.Utf8, "sector": pl.Utf8, "exchange": pl.Utf8,
            "fiscal_year_end": pl.Utf8, "hq_city": pl.Utf8, "hq_state": pl.Utf8,
            "hq_street": pl.Utf8, "hq_zip": pl.Utf8, "phone": pl.Utf8,
            "state_of_incorporation": pl.Utf8, "entity_type": pl.Utf8,
            "fetched_at": pl.Utf8,
        }
        return pl.DataFrame(rows, schema=schema) if rows else pl.DataFrame(schema=schema)
