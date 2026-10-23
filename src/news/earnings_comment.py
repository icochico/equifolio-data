"""The earnings comment: two or three sentences on a company's latest reported quarter.

The comment opens with a deterministic lead that dates the quarter and the filing, then
model sentences that may only describe the reported figures (growth, margin, position
against the company's own guidance). It never says why a share price moved, and a quarter
more than STALE_DAYS old says so when served (`with_stale_notice`).
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from src.news import writer
from src.transform import analyst_llm
from src.news.writer import Fact

_log = logging.getLogger(__name__)

STALE_DAYS = 120
LOOKBACK_DAYS = 400
MAX_SENTENCES = 3
MAX_CHARS = 220
BATCH = 100
MAX_CALLS = 500
REJECT_DAYS = 7
GUIDANCE_WINDOW_DAYS = 10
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
    guidance: dict[str, tuple[float, float]] = field(default_factory=dict)


# --- dates and numbers -------------------------------------------------------

def _day(d: date) -> str:
    return f"{d.strftime('%b')} {d.day}, {d.year}"


def lead(q: QuarterFacts, today: date) -> str:
    return f"Quarter ended {_day(q.period_end)} (filed {_day(q.filed)}): "


def _scale(v: float) -> tuple[float, str]:
    a = abs(v)
    return (1e9, " billion") if a >= 1e9 else (1e6, " million") if a >= 1e6 else (1.0, "")


def _money(v: float) -> str:
    div, word = _scale(v)
    sign = "-" if v < 0 else ""
    return f"{sign}${abs(v) / div:.1f}{word}" if word else f"{sign}${abs(v):,.0f}"


def _in_text_units(v: float) -> float:
    """`v` as the number its text form shows ($400.0 million -> 400.0)."""
    return round(v / _scale(v)[0], 1) if _scale(v)[1] else round(v, 0)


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
                        {"guidance_low": _in_text_units(lo), "guidance_high": _in_text_units(hi)},
                        "earnings_context"))
    return out


# --- comment -------------------------------------------------------------------

def comment(q: QuarterFacts, today: date, complete, ch) -> str | None:
    fs = facts(q)
    if not fs:
        return None
    sentences = writer.write(TASK, f"{q.symbol}:{q.period_end}", _INSTRUCTIONS, fs, max_sentences=MAX_SENTENCES,
                             max_chars=MAX_CHARS, complete=complete, ch=ch)
    if not sentences:
        return None
    # Stored without the stale notice: the API adds it when served (`with_stale_notice`),
    # so a comment written while fresh does not stay "fresh" forever.
    return lead(q, today) + " ".join(s.text for s in sentences)


def with_stale_notice(text: str, period_end: date, today: date) -> str:
    """`text` with STALE_TAIL when the quarter ended more than STALE_DAYS before `today`. A tail
    already stored (rows written before the notice moved to serve time) is dropped first."""
    if text.endswith(STALE_TAIL):
        text = text[:-len(STALE_TAIL)]
    return text + STALE_TAIL if (today - period_end).days > STALE_DAYS else text


# --- store ---------------------------------------------------------------------

def _fq(fp: str) -> int:
    m = re.fullmatch(r"Q([1-4])", (fp or "").upper())
    return int(m.group(1)) if m else (4 if (fp or "").upper() == "FY" else 0)


def _d(v) -> date:
    return v.date() if hasattr(v, "date") else v


def latest_quarter(ch, symbol: str, today: date | None = None) -> QuarterFacts | None:
    rows = ch.query(
        "SELECT period_end, field, argMax(value, filed), max(filed), argMax(fy, filed), argMax(fp, filed) "
        "FROM financials_std WHERE symbol = {s:String} AND period_type = 'quarterly' "
        "AND field IN {f:Array(String)} GROUP BY period_end, field", parameters={"s": symbol, "f": list(FIELDS)},
    ).result_rows
    by_end: dict[date, dict[str, tuple]] = {}
    for pe, fld, val, filed, fy, fp in rows:
        if today is not None and _d(pe) > today:
            continue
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
    guidance = _guidance(ch, symbol, end, filed, fy, fq)
    if not guidance:
        _log.debug("earnings comment: no like-for-like revenue guidance for %s quarter ending %s", symbol, end)
    return QuarterFacts(symbol, end, filed, fy, fq, {k: v[0] for k, v in cur.items()},
                        near(350, 380), guidance)


_GUIDE_SQL = ("SELECT low, high FROM company_guidance WHERE symbol = {s:String} AND scope = 'quarter' "
              "AND metric = {m:String} AND basis = '' AND unit = 'usd' AND filed <= {filed:Date} AND ")


def _guidance(ch, symbol, end, filed, fy, fq) -> dict[str, tuple[float, float]]:
    """Newest like-for-like revenue guidance for the quarter: by period end (the guidance ingest's
    fiscal-year labels can differ from financials_std's), else by fiscal labels."""
    p = {"s": symbol, "m": GUIDANCE_METRIC, "filed": filed}
    tail = " ORDER BY filed DESC, ingested_at DESC LIMIT 1"
    rows = ch.query(_GUIDE_SQL + "period_end BETWEEN {a:Date} AND {b:Date}" + tail,
                    parameters=p | {"a": end - timedelta(days=GUIDANCE_WINDOW_DAYS),
                                    "b": end + timedelta(days=GUIDANCE_WINDOW_DAYS)}).result_rows
    if not rows and fy and fq:
        rows = ch.query(_GUIDE_SQL + "fiscal_year = {fy:UInt16} AND fiscal_quarter = {fq:UInt8}" + tail,
                        parameters=p | {"fy": fy, "fq": fq}).result_rows
    return {GUIDANCE_METRIC: (float(rows[0][0]), float(rows[0][1]))} if rows and (rows[0][0] or rows[0][1]) else {}


def _candidates(ch, today: date, symbols: list[str] | None) -> list[tuple[str, date, date]]:
    """(symbol, latest quarterly period_end <= today, its latest filed) for non-funds, in one query."""
    where = "AND symbol IN {s:Array(String)} " if symbols is not None else ""
    rows = ch.query(
        "SELECT symbol, period_end, max(filed) FROM financials_std "
        "WHERE period_type = 'quarterly' AND field IN {f:Array(String)} "
        "AND period_end >= {since:Date} AND period_end <= {today:Date} " + where +
        "AND symbol NOT IN (SELECT ticker FROM fund_tickers) "
        "GROUP BY symbol, period_end ORDER BY symbol, period_end DESC LIMIT 1 BY symbol",
        parameters={"f": list(FIELDS), "since": today - timedelta(days=LOOKBACK_DAYS), "today": today,
                    "s": sorted(set(symbols or []))}).result_rows
    return [(r[0], _d(r[1]), _d(r[2])) for r in rows]


def run(ch, today: date, symbols: list[str] | None = None, complete=writer.DEFAULT,
        max_calls: int | None = MAX_CALLS) -> int:
    """Write a comment for each non-fund symbol whose latest quarter has none, or whose stored
    comment predates the quarter's latest filing (a restatement). At most `max_calls` model calls
    (None: no cap). A model that gives nothing, or a recent rejection, writes no row."""
    if symbols is not None and not symbols:
        return 0
    if complete is writer.DEFAULT:
        complete = analyst_llm.gemini_completion(writer.NEWS_MODEL)
    if complete is None:
        _log.warning("earnings comment: no model available, nothing written")
        return 0
    cands = _candidates(ch, today, symbols)
    stored = {(r[0], _d(r[1])): _d(r[2]) for r in ch.query(
        "SELECT symbol, period_end, filed FROM news_earnings_comment FINAL").result_rows}
    rejected = {r[0] for r in ch.query(
        "SELECT DISTINCT subject FROM news_rejections WHERE task = {t:String} AND at >= {since:DateTime}",
        parameters={"t": TASK, "since": datetime.combine(today - timedelta(days=REJECT_DAYS), time())}).result_rows}
    written = failed = skipped = capped = calls = 0
    rows: list = []

    def flush():
        nonlocal rows
        if rows:
            ch.insert("news_earnings_comment", rows,
                      column_names=["symbol", "period_end", "filed", "text", "figures"])
            rows = []

    try:
        for sym, pe, filed in cands:
            if stored.get((sym, pe), date.min) >= filed or f"{sym}:{pe}" in rejected:
                skipped += 1
                continue
            if max_calls is not None and calls >= max_calls:
                capped += 1
                continue
            try:
                q = latest_quarter(ch, sym, today)
                fs = facts(q) if q else []
                if not fs:
                    skipped += 1
                    continue
                calls += 1
                text = comment(q, today, complete, ch)
            except Exception as exc:  # noqa: BLE001 - one symbol must not stop the run
                _log.warning("earnings comment: %s failed: %s", sym, type(exc).__name__)
                failed += 1
                continue
            if text:
                rows.append([sym, q.period_end, q.filed, text,
                             json.dumps({f.id: f.figures for f in fs}, sort_keys=True)])
                written += 1
                if len(rows) >= BATCH:
                    flush()
    finally:
        flush()
    _log.info("earnings comment: written %d, failed %d, skipped %d, capped %d", written, failed, skipped, capped)
    return written
