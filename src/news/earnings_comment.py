"""The earnings comment: two or three sentences on a company's latest reported quarter.

The comment opens with a deterministic lead that dates the quarter and the filing, then
model sentences that may only describe the reported figures (growth, margin, position
against the company's own guidance). It never says why a share price moved, and a quarter
more than STALE_DAYS old says so.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from src.news import writer
from src.news.writer import Fact

_log = logging.getLogger(__name__)

STALE_DAYS = 120
LOOKBACK_DAYS = 400
MAX_SENTENCES = 3
MAX_CHARS = 220
STALE_TAIL = f" These figures are more than {STALE_DAYS} days old."
TASK = "earnings_comment"

FIELDS = ("revenue", "operating_income", "net_income", "eps_diluted")
#: Guidance is compared like for like: the GAAP revenue figure against guidance with basis ''.
GUIDANCE_METRIC = "revenue"

_INSTRUCTIONS = (
    "Write 2 or 3 short sentences (each under 200 characters) describing a company's latest "
    "reported quarter from the facts below: revenue, operating income, net income and diluted "
    "EPS growth against the same quarter a year earlier, operating margin and where revenue "
    "landed against the company's own guidance. Be purely descriptive. Never say why anything "
    "happened and never mention the stock, the share price, investors or the market; do not use "
    "the words because, due to, driven by, after, following or as a result. Do not predict. "
    "Do not state the quarter's dates; they are added separately. Cite the fact id for each "
    "sentence, and use each number exactly as written in the fact you cite.")


@dataclass
class QuarterFacts:
    symbol: str
    period_end: date
    filed: date
    fy: int
    fq: int
    values: dict[str, float]
    year_ago: dict[str, float] = field(default_factory=dict)
    prior: dict[str, float] = field(default_factory=dict)
    guidance: dict[str, tuple[float, float]] = field(default_factory=dict)


# --- dates and numbers -------------------------------------------------------

def _day(d: date) -> str:
    return f"{d.strftime('%b')} {d.day}, {d.year}"


def lead(q: QuarterFacts, today: date) -> str:
    return f"Quarter ended {_day(q.period_end)} (filed {_day(q.filed)}): "


def _money(v: float) -> str:
    a = abs(v)
    sign = "-" if v < 0 else ""
    if a >= 1e9:
        return f"{sign}${a / 1e9:.1f} billion"
    if a >= 1e6:
        return f"{sign}${a / 1e6:.1f} million"
    return f"{sign}${a:,.0f}"


def _eps(v: float) -> str:
    return f"{'-' if v < 0 else ''}${abs(v):.2f}"


def _pct(v: float) -> str:
    return f"{v:+.1f}%"


def _growth(now: float | None, then: float | None) -> float | None:
    if now is None or then is None or then <= 0:
        return None
    return round((now / then - 1) * 100, 1)


def _margin(v: dict[str, float]) -> float | None:
    rev, op = v.get("revenue"), v.get("operating_income")
    if rev is None or op is None or rev <= 0:
        return None
    return round(op / rev * 100, 1)


# --- facts ---------------------------------------------------------------------

_LABEL = {"revenue": ("rev", "Revenue", _money), "operating_income": ("oi", "Operating income", _money),
          "net_income": ("ni", "Net income", _money), "eps_diluted": ("eps", "Diluted EPS", _eps)}


def facts(q: QuarterFacts) -> list[Fact]:
    out: list[Fact] = []
    for name in FIELDS:
        key, label, fmt = _LABEL[name]
        now = q.values.get(name)
        if now is None:
            continue
        then = q.year_ago.get(name)
        g = _growth(now, then)
        if g is not None:
            out.append(Fact(f"{key}_yoy",
                            f"{label} {fmt(now)}, {_pct(g)} versus the same quarter a year earlier ({fmt(then)}).",
                            {f"{name}_yoy_pct": g}, "earnings_context"))
        else:
            out.append(Fact(f"{key}_level", f"{label} was {fmt(now)} in the quarter.", {}, "earnings_context"))

    m, m0 = _margin(q.values), _margin(q.year_ago)
    if m is not None:
        figs = {"operating_margin_pct": m}
        text = f"Operating margin was {m:.1f}% of revenue"
        if m0 is not None:
            d = round(m - m0, 1)
            figs |= {"operating_margin_year_ago_pct": m0, "operating_margin_change_pts": d}
            text += f", {d:+.1f} points versus {m0:.1f}% a year earlier"
        out.append(Fact("op_margin", text + ".", figs, "earnings_context"))

    rng, rev = q.guidance.get(GUIDANCE_METRIC), q.values.get("revenue")
    if rng and rev is not None:
        lo, hi = rng
        pos = "above" if rev > hi else "below" if rev < lo else "within"
        out.append(Fact("rev_guidance",
                        f"Revenue of {_money(rev)} was {pos} the company's own guidance range of "
                        f"{_money(lo)} to {_money(hi)} for the quarter.",
                        {"guidance_low": round(lo / 1e9, 1), "guidance_high": round(hi / 1e9, 1)},
                        "earnings_context"))
    return out


# --- comment -------------------------------------------------------------------

def comment(q: QuarterFacts, today: date, complete, ch) -> str | None:
    fs = facts(q)
    if not fs:
        return None
    sentences = writer.write(TASK, q.symbol, _INSTRUCTIONS, fs, max_sentences=MAX_SENTENCES,
                             max_chars=MAX_CHARS, complete=complete, ch=ch)
    if not sentences:
        return None
    text = lead(q, today) + " ".join(s.text for s in sentences)
    if (today - q.period_end).days > STALE_DAYS:
        text += STALE_TAIL
    return text


# --- store ---------------------------------------------------------------------

def _fq(fp: str) -> int:
    m = re.fullmatch(r"Q([1-4])", (fp or "").upper())
    return int(m.group(1)) if m else (4 if (fp or "").upper() == "FY" else 0)


def _d(v) -> date:
    return v.date() if hasattr(v, "date") else v


def latest_quarter(ch, symbol: str) -> QuarterFacts | None:
    rows = ch.query(
        "SELECT period_end, field, argMax(value, filed), max(filed), argMax(fy, filed), argMax(fp, filed) "
        "FROM financials_std WHERE symbol = {s:String} AND period_type = 'quarterly' "
        "AND field IN {f:Array(String)} GROUP BY period_end, field", parameters={"s": symbol, "f": list(FIELDS)},
    ).result_rows
    by_end: dict[date, dict[str, tuple]] = {}
    for pe, fld, val, filed, fy, fp in rows:
        by_end.setdefault(_d(pe), {})[fld] = (float(val), _d(filed), int(fy), fp)
    if not by_end:
        return None
    end = max(by_end)

    def near(lo: int, hi: int) -> dict[str, float]:
        for e in sorted(by_end, reverse=True):
            if lo <= (end - e).days <= hi:
                return {k: v[0] for k, v in by_end[e].items()}
        return {}

    cur = by_end[end]
    filed = max(v[1] for v in cur.values())
    fy = next((v[2] for v in cur.values() if v[2]), 0)
    fq = next((_fq(v[3]) for v in cur.values() if _fq(v[3])), 0)
    guidance: dict[str, tuple[float, float]] = {}
    if fy and fq:
        for lo, hi in ch.query(
                "SELECT argMax(low, filed), argMax(high, filed) FROM company_guidance "
                "WHERE symbol = {s:String} AND scope = 'quarter' AND metric = {m:String} AND basis = '' "
                "AND unit = 'usd' AND fiscal_year = {fy:UInt16} AND fiscal_quarter = {fq:UInt8} "
                "AND filed <= {filed:Date} HAVING count() > 0",
                parameters={"s": symbol, "m": GUIDANCE_METRIC, "fy": fy, "fq": fq, "filed": filed}).result_rows:
            if lo is not None and hi is not None and (lo or hi):
                guidance[GUIDANCE_METRIC] = (float(lo), float(hi))
    return QuarterFacts(symbol, end, filed, fy, fq, {k: v[0] for k, v in cur.items()},
                        near(350, 380), near(80, 100), guidance)


def _universe(ch, today: date) -> list[str]:
    return sorted(r[0] for r in ch.query(
        "SELECT DISTINCT symbol FROM financials_std WHERE period_type = 'quarterly' "
        "AND period_end >= {since:Date}", parameters={"since": today - timedelta(days=LOOKBACK_DAYS)}
    ).result_rows)


def run(ch, today: date, symbols: list[str] | None = None, complete=writer.DEFAULT) -> int:
    """Write a comment for each symbol whose latest quarter has none. Funds are skipped.
    A model that gives nothing writes no row, so that quarter is tried again next run."""
    syms = sorted(set(symbols)) if symbols is not None else _universe(ch, today)
    if not syms:
        return 0
    funds = {r[0] for r in ch.query("SELECT DISTINCT ticker FROM fund_tickers "
                                    "WHERE ticker IN {s:Array(String)}", parameters={"s": syms}).result_rows}
    have = {(r[0], _d(r[1])) for r in ch.query(
        "SELECT symbol, period_end FROM news_earnings_comment FINAL WHERE symbol IN {s:Array(String)}",
        parameters={"s": syms}).result_rows}
    rows = []
    for sym in syms:
        if sym in funds:
            continue
        try:
            q = latest_quarter(ch, sym)
            if q is None or (sym, q.period_end) in have:
                continue
            text = comment(q, today, complete, ch)
        except Exception as exc:  # noqa: BLE001 - one symbol must not stop the run
            _log.warning("earnings comment: %s failed: %s", sym, type(exc).__name__)
            continue
        if text:
            figs = {f.id: f.figures for f in facts(q)}
            rows.append([sym, q.period_end, q.filed, text, json.dumps(figs, sort_keys=True)])
    if rows:
        ch.insert("news_earnings_comment", rows, column_names=["symbol", "period_end", "filed", "text", "figures"])
    return len(rows)
