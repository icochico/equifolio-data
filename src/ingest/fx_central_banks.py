"""Exchange rates the ECB does not publish, from the issuing central banks.

The ECB reference set covers 41 currencies and none of Argentina's, Chile's,
Peru's, Colombia's or Kazakhstan's. Eighteen listed filers report in those, so
their statements could not be translated and were skipped — Ecopetrol,
Credicorp, Telecom Argentina, Bank of Chile, Kaspi among them. Skipping was
correct while the alternative was a peso figure in a dollar column; this
supplies the rates instead.

Each series is the official one, quoted as local currency per US dollar:

    ARS  BCRA   api.bcra.gob.ar      tipo de cambio de referencia
    PEN  BCRP   estadisticas.bcrp    TC interbancario, venta (PD04638PD)
    COP  BanRep datos.gov.co         TRM (tasa representativa del mercado)
    KZT  NBK    nationalbank.kz      official rate
    CLP  mindicador.cl               dolar observado, mirrored from the Banco
                                     Central de Chile, whose own API requires
                                     registration

Rows are stored base='USD' (1 USD = `rate` units of `quote`), beside the ECB's
base='EUR' rows, and `transform/fx.py` reads both. Parsers are pure and
fixture-tested; fetchers hit the network.

CLI:  python -m src.ingest.fx_central_banks 2009-01-01
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from datetime import date, timedelta

UA = "findata/0.1 (fx; contact via SEC_USER_AGENT)"


def _get(url: str, timeout: int = 60) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
                return r.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)
    raise RuntimeError("unreachable")


def _get_json_text(url: str, attempts: int = 5) -> str:
    """Fetch a JSON endpoint, retrying when the body is not JSON.

    The BCRP intermittently answers a quick succession of requests with a small
    HTML bot-check page instead of data (seen on 2015, 2020 and 2026 of one
    run). Parsing that failed the whole currency; it is retried with a growing
    pause, and a persistent failure names the endpoint."""
    for attempt in range(attempts):
        text = _get(url)
        try:
            json.loads(text)
            return text
        except ValueError:
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"not JSON after {attempts} attempts: {url}")


def _row(quote: str, dt: str, rate: float) -> dict:
    return {"base": "USD", "quote": quote, "dt": dt, "rate": float(rate)}


# ----------------------------------------------------------------- parsers (pure)

def parse_bcra(text: str) -> list[dict]:
    out = []
    for day in json.loads(text).get("results", []):
        for d in day.get("detalle", []):
            if d.get("codigoMoneda") == "USD" and d.get("tipoCotizacion"):
                out.append(_row("ARS", day["fecha"], d["tipoCotizacion"]))
    return out


_ES_MONTHS = {"ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6,
              "jul": 7, "ago": 8, "set": 9, "sep": 9, "oct": 10, "nov": 11, "dic": 12}


def parse_bcrp(text: str) -> list[dict]:
    """BCRP labels days "31.Dic.25" and marks holidays "n.d." (no data)."""
    out = []
    for p in json.loads(text).get("periods", []):
        v = (p.get("values") or ["n.d."])[0]
        if v in ("n.d.", "", None):
            continue
        m = re.match(r"(\d{1,2})\.(\w{3})\.(\d{2})", p.get("name", ""))
        if not m:
            continue
        month = _ES_MONTHS.get(m.group(2).lower())
        if not month:
            continue
        d = date(2000 + int(m.group(3)), month, int(m.group(1)))
        out.append(_row("PEN", d.isoformat(), float(v)))
    return out


def parse_trm(text: str) -> list[dict]:
    """A TRM is valid from `vigenciadesde` through `vigenciahasta` — a Friday's
    rate covers the weekend. Stored at its first day; the as-of lookup carries it
    forward, which is exactly its validity window."""
    return [_row("COP", r["vigenciadesde"][:10], r["valor"])
            for r in json.loads(text) if r.get("valor") and r.get("vigenciadesde")]


def parse_mindicador(text: str) -> list[dict]:
    return [_row("CLP", s["fecha"][:10], s["valor"])
            for s in json.loads(text).get("serie", []) if s.get("valor")]


def parse_nbk(text: str, on: str) -> list[dict]:
    m = re.search(r"<title>USD</title>\s*<description>([\d.]+)</description>\s*<quant>(\d+)</quant>",
                  text)
    if not m:
        return []
    return [_row("KZT", on, float(m.group(1)) / int(m.group(2)))]


# ------------------------------------------------------------------ fetchers (net)

def _years(start: date, end: date):
    for y in range(start.year, end.year + 1):
        yield max(start, date(y, 1, 1)), min(end, date(y, 12, 31))


def fetch_ars(start: date, end: date) -> list[dict]:
    out = []
    for a, b in _years(start, end):
        url = (f"https://api.bcra.gob.ar/estadisticascambiarias/v1.0/Cotizaciones/USD"
               f"?fechadesde={a}&fechahasta={b}&limit=1000")
        out += parse_bcra(_get_json_text(url))
    return out


def fetch_pen(start: date, end: date) -> list[dict]:
    out = []
    for a, b in _years(start, end):
        out += parse_bcrp(_get_json_text(
            f"https://estadisticas.bcrp.gob.pe/estadisticas/series/api/PD04638PD/json/{a}/{b}"))
        time.sleep(1.0)  # the bot check trips on back-to-back requests
    return out


def fetch_cop(start: date, end: date) -> list[dict]:
    q = (f"https://www.datos.gov.co/resource/32sa-8pi3.json?$limit=50000"
         f"&$where=vigenciadesde%3E='{start}T00:00:00'")
    return parse_trm(_get_json_text(q))


def fetch_clp(start: date, end: date) -> list[dict]:
    out = []
    for y in range(start.year, end.year + 1):
        out += parse_mindicador(_get_json_text(f"https://mindicador.cl/api/dolar/{y}"))
    return [r for r in out if start.isoformat() <= r["dt"] <= end.isoformat()]


def fetch_kzt(start: date, end: date) -> list[dict]:
    """NBK serves one day per request. Business days only; the as-of lookup
    carries a Friday's rate through the weekend."""
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            on = d.isoformat()
            try:
                out += parse_nbk(_get(
                    f"https://nationalbank.kz/rss/get_rates.cfm?fdate={d:%d.%m.%Y}", 30), on)
            except Exception:  # noqa: BLE001 - one missing day is carried over
                pass
            time.sleep(0.15)
        d += timedelta(days=1)
    return out


FETCHERS = {"ARS": fetch_ars, "PEN": fetch_pen, "COP": fetch_cop,
            "CLP": fetch_clp, "KZT": fetch_kzt}

#: Earliest date fetched per currency, where it is later than the run's start.
#: NBK serves a single day per request; Kaspi, the only KZT filer, lists from
#: 2024, so 2018 covers every period it has filed at a fraction of the calls.
EARLIEST = {"KZT": date(2018, 1, 1)}


def collect(start: date, end: date, log=print) -> list[dict]:
    """Every central-bank rate in [start, end]; one bank's outage is logged, not raised."""
    rows: list[dict] = []
    for ccy, fetch in FETCHERS.items():
        try:
            got = fetch(max(start, EARLIEST.get(ccy, start)), end)
        except Exception as exc:  # noqa: BLE001 - one bank's outage must not sink the rest
            log(f"[fx-cb] {ccy}: FAILED {str(exc)[:100]}")
            continue
        dates = sorted(r["dt"] for r in got)
        log(f"[fx-cb] {ccy}: {len(got):,} rates  {dates[0] if dates else '-'} -> "
            f"{dates[-1] if dates else '-'}")
        rows += got
    return rows


def write_silver(rows: list[dict], data_dir, partition: str, name: str = "part-cb") -> "Path":
    """Written beside the ECB's `data.parquet` in the same fx partition, so the
    nightly load picks both up and neither run replaces the other's file."""
    from pathlib import Path

    import polars as pl

    outdir = Path(data_dir) / "silver" / "fx" / f"dt={partition}"
    outdir.mkdir(parents=True, exist_ok=True)
    out = outdir / f"{name}.parquet"
    schema = {"base": pl.Utf8, "quote": pl.Utf8, "dt": pl.Utf8, "rate": pl.Float64}
    pl.DataFrame(rows, schema=schema).write_parquet(out)
    return out


#: Days re-read each night. A bank that publishes late, or a missed run, is
#: healed by the next; rates are keyed (quote, dt), so a re-read replaces itself.
NIGHTLY_LOOKBACK_DAYS = 14


def ingest_nightly(as_of: str, data_dir) -> int:
    """The trailing window, for the scheduler's `ingest:fx` job."""
    end = date.fromisoformat(as_of)
    rows = collect(end - timedelta(days=NIGHTLY_LOOKBACK_DAYS), end,
                   log=lambda m: print(m, flush=True))
    if rows:
        write_silver(rows, data_dir, as_of)
    return len(rows)


def main() -> int:
    import os

    from src.cli import _ch_client
    from src.load import clickhouse

    start = date.fromisoformat(sys.argv[1] if len(sys.argv) > 1 else "2009-01-01")
    end = date.today()
    rows = collect(start, end, log=lambda m: print(m, flush=True))
    if not rows:
        return 1
    part = f"{end.isoformat()}-cb"
    write_silver(rows, os.environ.get("DATA_DIR", "./data"), part, name="data")
    n = clickhouse.load(_ch_client(), "fx", part)
    print(f"[fx-cb] loaded {n:,} rows", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
