"""The earnings comment: two or three sentences on a company's latest reported quarter.

No job writes it. When a user asks, the app's model writes it from `task_for` (the latest
quarter and its facts) under INSTRUCTIONS; the stored comment opens with the deterministic
`lead` that dates the quarter and the filing, then sentences that may only describe the
reported figures (growth, margin, position against the company's own guidance). It never says
why a share price moved, and a quarter more than STALE_DAYS old says so when served
(`with_stale_notice`).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from src import share_classes
from src.limits import MAX_EPS
from src.news.writer import Fact

_log = logging.getLogger(__name__)

STALE_DAYS = 120
MAX_SENTENCES = 3
MAX_CHARS = 220
GUIDANCE_WINDOW_DAYS = 10
STALE_TAIL = f" These figures are more than {STALE_DAYS} days old."
TASK = "earnings_comment"

FIELDS = ("revenue", "operating_income", "net_income", "eps_diluted")
#: Guidance is compared like for like: the GAAP revenue figure against guidance with basis ''.
GUIDANCE_METRIC = "revenue"

INSTRUCTIONS = (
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


# --- on-request task -----------------------------------------------------------

def task_for(ch, symbol: str, today: date) -> tuple[QuarterFacts, list[Fact]] | None:
    """The latest quarter and its facts for the on-request writer; None when there is no quarter
    or no figure to describe."""
    q = latest_quarter(ch, symbol.upper(), today)
    fs = facts(q) if q else []
    return (q, fs) if fs else None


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
        f"SELECT period_end, field, argMax({share_classes.own_value()}, filed), max(filed), "
        "argMax(fy, filed), argMax(fp, filed) "
        "FROM financials_std WHERE symbol = {s:String} AND period_type = 'quarterly' "
        "AND field IN {f:Array(String)} GROUP BY period_end, field", parameters={"s": symbol, "f": list(FIELDS)},
    ).result_rows
    by_end: dict[date, dict[str, tuple]] = {}
    for pe, fld, val, filed, fy, fp in rows:
        if today is not None and _d(pe) > today:
            continue
        if fld == "eps_diluted" and abs(val) > MAX_EPS:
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
