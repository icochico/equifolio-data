"""A foreign filer's full quarterly statements from its 6-K, read with the
labels its own 20-F taught.

`sixk_results` proves five income lines, and only for a year whose four
quarters sum to the 20-F. A 20-F that restates the year after the release
leaves nothing: Nebius's audited 2025 net income is $82.5M where its release
printed $101.7M, so the year never proved, and every later quarter, whose
year-ago anchor was that year's, never proved either. Its quarters showed
revenue and nothing else: no net income, no balance sheet, no cash flow, though
each 6-K carries all three.

Nothing here is taken on the strength of a label either. Three things are
proven before a figure is read:

1. **What a row is.** A row's label means a field only where the row, in a
   column matching at least two other fields of the same 20-F year, prints that
   field's audited figure. Labels are the company's own ("Property and
   equipment, net", "Net income / (loss)"), learned from any of its documents —
   restated year-ago columns included — and a label that ever matches two
   fields means neither.
2. **Which column, at which scale.** An income statement's quarter column is
   the one where revenue equals the quarter `sixk_results` proved. A balance
   sheet's prior column must match the 20-F's year end on three fields; the
   quarter is then the one other column every matched row prints. A cash-flow
   statement's year-to-date column is the one its header names, at the scale
   the document's other statements proved.
3. **One answer.** The release and the interim statements of one quarter, and
   every row a field was learned under, must agree, or the field is left out.

Quarters are as first released, from the 6-K reporting them. A 20-F year's
fourth quarter is the year less its first nine months, as for a 10-K filer; a
balance at the year end is the 20-F's. A (quarter, field) already on file —
XBRL, or `sixk_results` — is left alone.
"""
from __future__ import annotations

import bisect
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache

from src.ingest import sixk_results as sk
from src.ingest.earnings_release import SCALES, _label
from src.ingest.flash_results import names_period

#: A column must match this many fields of one 20-F year to teach labels.
MIN_FIELDS = 3
_DASHES = {"—", "–", "-"}
_ZW = "\u200b"
#: Labels that mean nothing without the heading above them.
_GENERIC = {"basic", "diluted"}
_YTD = re.compile(r"\b(six|nine|twelve|6|9|12)\s+months\b|\byears?\s+ended\b|\bfull\s+year\b", re.I)


@lru_cache(maxsize=1)
def kinds() -> dict[str, tuple[str, str]]:
    """(statement, unit) per registry field, from the XBRL map: the fields a
    6-K may fill are the fields a filing fills."""
    from src.transform.normalize import load_map

    return {f["field"]: (f.get("statement", "income"), f.get("unit", "currency"))
            for f in load_map() if f.get("statement") in ("income", "balance", "cashflow")}


@dataclass
class Doc:
    accession: str
    filed: date
    tables: list


@dataclass(frozen=True)
class Learned:
    field: str
    #: -1 where the line is printed as an outflow (capex) the registry holds positive.
    sign: int
    #: The line's unit against the statement's: 1e-6 for EPS beside $ millions.
    ratio: float


@dataclass
class Reading:
    flows: dict[str, float] = field(default_factory=dict)
    ytd: dict[str, float] = field(default_factory=dict)
    balance: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class _Row:
    key: str
    vals: dict[int, float]
    #: The printed precision per column: 0.1 for "3,678.1". A printed figure is
    #: the filed one to half its last digit, and no closer.
    units: dict[int, float]


_DECIMALS = re.compile(r"\d[\d,]*(?:\.(\d+))?")


def _value(cell: str) -> tuple[float, float] | None:
    """(figure, the unit of its last digit), a dash being zero."""
    c = cell.replace(_ZW, "").strip()
    if c in _DASHES:
        return 0.0, 1.0
    v = sk.number(c)
    if v is None:
        return None
    m = _DECIMALS.search(c)
    return v, 10.0 ** -len(m.group(1) or "") if m else 1.0


#: Wording a company varies from one release to the next around the same line:
#: "Net cash provided by / (used in) investing activities" is "Net cash used in
#: investing activities" a quarter later, "Income tax expense / (benefit)" is
#: "Income tax expense". Parenthesised alternates and the direction words go.
_ALTERNATE = re.compile(r"\s*/?\s*\([^)]*\)")
_FILLER = re.compile(r"\b(provided|by|used|in)\b|/")


def _key(label: str) -> str:
    return re.sub(r"\s+", " ", _FILLER.sub(" ", _ALTERNATE.sub(" ", label))).strip()


def rows_of(t: list[list[str]]) -> list[_Row]:
    """Rows with figures, keyed by label, or by the heading above and the label
    where a label repeats in the table or is a bare "Basic" or "Diluted"."""
    clean = [[c.replace(_ZW, " ").strip() for c in r] for r in t]
    labels = [_key(_label(r)) for r in clean]
    counts = Counter(labels)
    out, heading = [], ""
    for r, lb in zip(clean, labels):
        if any(c.endswith("%") for c in r[1:]):
            continue  # a ratio row ("as a percentage of revenues"), not a line
        parsed = {j: pv for j, c in enumerate(r) if j > 0 and (pv := _value(c)) is not None}
        if not parsed:
            heading = lb or heading
            continue
        if lb:
            out.append(_Row(lb if counts[lb] == 1 and lb not in _GENERIC else f"{heading}|{lb}",
                            {j: v for j, (v, _) in parsed.items()}, {j: u for j, (_, u) in parsed.items()}))
    return out


def _tol(unit: float, scale: float) -> float:
    """Half the printed figure's last digit, at `scale`, and a hair."""
    return 0.51 * unit * scale + 1e-9


def _identifying(v: float, unit: float) -> bool:
    """At least three significant digits: a figure that says which line it is.
    Over a company's few dozen documents a two-digit one ("4.5") equals some
    20-F figure by chance."""
    return abs(v) >= 100 * unit


def _significant(v: float, unit: float) -> bool:
    """At least two significant digits: "4" (a note reference) or "0.1" is too
    short a figure to identify anything."""
    return abs(v) >= 10 * unit


def _scales(fld: str) -> tuple[float, ...]:
    return (1.0,) if kinds().get(fld, ("", ""))[1] == "per_share" else SCALES


# ------------------------------------------------------------------ learning


def learn(docs_tables: list[list], annual: dict[str, dict[date, float]]) -> dict[str, Learned]:
    """{label: Learned} from every column, in every document, that prints at
    least `MIN_FIELDS` fields of one 20-F year as filed."""
    known = {f: by for f, by in annual.items() if f in kinds()}
    years = sorted({y for by in known.values() for y in by})
    # Per year, the filed figures sorted for bisection.
    index = {y: sorted((v, f) for f, by in known.items() if (v := by.get(y))) for y in years}
    # Per label, what every column it matched in agrees it is: a label that
    # matched debt_noncurrent and debt_total in a year they were equal, and
    # debt_noncurrent alone in another, is debt_noncurrent.
    seen: dict[str, set[Learned]] = {}
    for tables in docs_tables:
        for t in tables:
            rows = rows_of(t)
            if len(rows) < MIN_FIELDS:
                continue
            for j in {j for r in rows for j in r.vals}:
                for y in years:
                    for key, hits in _column_matches(rows, j, index[y]):
                        seen[key] = seen[key] & hits if key in seen else hits
    return {k: h[0] for k, h in ((k, _basic_or_diluted(k, h)) for k, h in seen.items()) if len(h) == 1}


def _basic_or_diluted(key: str, hits: set[Learned]) -> list[Learned]:
    """A loss-maker's basic and diluted figures are one number (Nebius: -2.28
    and -2.28), so its per-share rows match both fields in every year. The
    figure proved the row a per-share (or share-count) line; the row's own
    word says which."""
    fields = {h.field for h in hits}
    for pair in ({"eps_basic", "eps_diluted"}, {"shares_basic", "shares_diluted"}):
        if fields == pair:
            word = key.rsplit("|", 1)[-1]
            pick = [h for h in hits if h.field.endswith("_diluted" if "diluted" in word else "_basic")]
            return pick if ("diluted" in word) != ("basic" in word) else []
    return list(hits)


def _column_matches(rows: list[_Row], j: int, filed: list[tuple[float, str]]):
    """(key, {Learned}) per row of column `j` that prints a filed figure, when
    the column prints at least `MIN_FIELDS` distinct fields at one scale."""
    if not filed:
        return []
    values = [v for v, _ in filed]
    hits: list[tuple[_Row, str, int, float]] = []
    for r in rows:
        v = r.vals.get(j)
        if not v or not _identifying(v, r.units[j]):
            continue
        for s in SCALES:
            tol = _tol(r.units[j], s)
            for sign in (1, -1):
                x = sign * v * s
                i = bisect.bisect_left(values, x - tol)
                while i < len(values) and values[i] <= x + tol:
                    f = filed[i][1]
                    # Only a cash flow is printed with the registry's sign
                    # flipped (capex as an outflow); anything else matching
                    # only once negated is a coincidence.
                    if s in _scales(f) and (sign > 0 or kinds()[f][0] == "cashflow"):
                        hits.append((r, f, sign, s))
                    i += 1
    # The statement's scale: the one most of its currency lines match at.
    money = Counter(s for _, f, _, s in hits if kinds()[f][1] == "currency")
    if not money:
        return []
    scale = money.most_common(1)[0][0]
    hits = [h for h in hits if kinds()[h[1]][1] != "currency" or h[3] == scale]
    # Two lines printing one field's figure, and differing elsewhere, are two
    # lines that happen to agree here: neither is the field. Lines equal in
    # every column (total assets, total liabilities and equity) are one line.
    rows_for: dict[str, list[_Row]] = {}
    for r, f, _, _ in hits:
        rows_for.setdefault(f, []).append(r)
    hits = [h for h in hits if all(x.vals == rows_for[h[1]][0].vals for x in rows_for[h[1]])]
    if len({f for _, f, _, _ in hits}) < MIN_FIELDS:
        return []
    by_key: dict[str, set[Learned]] = {}
    for r, f, sign, s in hits:
        by_key.setdefault(r.key, set()).add(Learned(f, sign, s / scale))
    return list(by_key.items())


# ------------------------------------------------------------------- reading


def read(tables: list, q: date, known_q: dict[str, float], prior: dict[str, float],
         labels: dict[str, Learned]) -> Reading:
    """The quarter `q` from one document's statements. `known_q` holds what is
    already proven for `q` (revenue), `prior` the 20-F's figures at the year
    end before it."""
    res = Reading()
    flows: dict[str, set[float]] = {}
    balance: dict[str, set[float]] = {}
    ytd: dict[str, set[float]] = {}
    doc_scales: set[float] = set()
    cash_tables = []
    for t in tables:
        rows = [r for r in rows_of(t) if r.key in labels]
        if not rows:
            continue
        stmts = {kinds()[labels[r.key].field][0] for r in rows}
        if "income" in stmts and (hit := _income_column(rows, known_q, labels)):
            j, s = hit
            doc_scales.add(s)
            for r in rows:
                lb = labels[r.key]
                if kinds()[lb.field][0] == "income" and j in r.vals:
                    flows.setdefault(lb.field, set()).add(round(lb.sign * r.vals[j] * s * lb.ratio, 4))
        if "balance" in stmts and (hit := _balance_columns(rows, prior, labels)):
            c, s = hit
            doc_scales.add(s)
            for r in rows:
                lb = labels[r.key]
                if kinds()[lb.field][0] == "balance" and c in r.vals:
                    balance.setdefault(lb.field, set()).add(round(lb.sign * r.vals[c] * s * lb.ratio, 4))
        if "cashflow" in stmts:
            cash_tables.append((t, rows))
    if len(doc_scales) == 1:
        s = next(iter(doc_scales))
        for t, rows in cash_tables:
            c = _ytd_column(t, rows, q, labels)
            # A cash-flow statement, not a statement of equity or a note that
            # also has a "Share-based compensation" row under the same header.
            if c is None or len({labels[r.key].field for r in rows
                                 if c in r.vals and kinds()[labels[r.key].field][0] == "cashflow"}) < MIN_FIELDS:
                continue
            for r in rows:
                lb = labels[r.key]
                if kinds()[lb.field][0] == "cashflow" and c in r.vals:
                    ytd.setdefault(lb.field, set()).add(round(lb.sign * r.vals[c] * s * lb.ratio, 4))
    res.flows = {f: v.pop() for f, v in flows.items() if len(v) == 1}
    res.balance = {f: v.pop() for f, v in balance.items() if len(v) == 1}
    res.ytd = {f: v.pop() for f, v in ytd.items() if len(v) == 1}
    return res


def _income_column(rows, known_q, labels) -> tuple[int, float] | None:
    """(column, scale) where a proven figure of the quarter sits; one answer,
    or columns that print the same figures (a first quarter's three months and
    year to date)."""
    found = set()
    for r in rows:
        lb = labels[r.key]
        ref = known_q.get(lb.field)
        if ref is None or kinds()[lb.field] != ("income", "currency"):
            continue
        for j, v in r.vals.items():
            for s in SCALES:
                if _significant(v, r.units[j]) and abs(lb.sign * v * s - ref) <= _tol(r.units[j], s):
                    found.add((j, s))
    if len({s for _, s in found}) != 1:
        return None
    cols = sorted(j for j, _ in found)
    if any(r.vals.get(cols[0]) != r.vals.get(c) for r in rows for c in cols[1:]):
        return None
    return cols[0], next(iter(found))[1]


def _balance_columns(rows, prior, labels) -> tuple[int, float] | None:
    """(quarter column, scale) of a balance sheet whose prior column prints
    the 20-F's year end on at least `MIN_FIELDS` fields."""
    votes: dict[tuple[int, float], dict[str, _Row]] = {}
    for r in rows:
        lb = labels[r.key]
        ref = prior.get(lb.field)
        if not ref or kinds()[lb.field][0] != "balance":
            continue
        for j, v in r.vals.items():
            for s in SCALES:
                if (_significant(v, r.units[j])
                        and abs(lb.sign * v * s * lb.ratio - ref) <= _tol(r.units[j], s * lb.ratio)):
                    votes.setdefault((j, s), {})[lb.field] = r
    good = [(js, by) for js, by in votes.items() if len(by) >= MIN_FIELDS]
    if len(good) != 1:
        return None
    (p, s), by = good[0]
    common = set.intersection(*(set(r.vals) for r in by.values())) - {p}
    return (common.pop(), s) if len(common) == 1 else None


def _ytd_column(t, rows, q: date, labels) -> int | None:
    """The column whose header names `q`, year to date where the table also
    prints the quarter alone."""
    heads = sk._column_headers([[c.replace(_ZW, " ") for c in r] for r in t])
    cols = {j for r in rows if kinds()[labels[r.key].field][0] == "cashflow" for j in r.vals}
    named = [j for j in cols if j < len(heads) and names_period(heads[j], q)]
    if len(named) > 1:
        named = [j for j in named if _YTD.search(heads[j])]
    return named[0] if len(named) == 1 else None


# ---------------------------------------------------------------- assembling


def _fiscal_year_quarters(q: date, fye: date) -> list[date]:
    _, fy = sk.fiscal_quarter(q, fye)
    return sk.quarter_ends(sk._month_end(fy, fye.month)) or []


def assemble(flows: dict[date, dict[str, float]], ytd: dict[date, dict[str, float]],
             balance: dict[date, dict[str, float]], annual: dict[str, dict[date, float]],
             existing: dict[tuple[date, str], float], fye: date) -> dict[tuple[date, str], float]:
    """{(quarter, field): value} for every quarter the readings and the 20-F
    give, discrete, that is not already on file."""
    out: dict[tuple[date, str], float] = {}

    def disc(q: date, f: str) -> float | None:
        return existing.get((q, f), out.get((q, f)))

    quarter_ends = set(flows) | set(ytd) | set(balance)
    quarter_ends |= {y for by in annual.values() for y in by if y.month == fye.month}
    years = {tuple(_fiscal_year_quarters(q, fye)) for q in quarter_ends}
    for qs in sorted(y for y in years if len(y) == 4):
        y_end = qs[-1]
        for f, (stmt, unit) in kinds().items():
            yearly = annual.get(f, {}).get(y_end)
            for k, q in enumerate(qs, start=1):
                if (q, f) in existing:
                    continue
                v = None
                if stmt == "balance":
                    v = yearly if k == 4 and yearly is not None else balance.get(q, {}).get(f)
                elif stmt == "income":
                    v = flows.get(q, {}).get(f)
                    if k == 4 and unit == "currency" and yearly is not None:
                        nine = [disc(p, f) for p in qs[:3]]
                        if all(x is not None for x in nine):
                            v = yearly - sum(nine)
                else:
                    total = yearly if k == 4 and yearly is not None else ytd.get(q, {}).get(f)
                    before = ytd.get(qs[k - 2], {}).get(f) if k > 1 else 0.0
                    if before is None:
                        parts = [disc(p, f) for p in qs[:k - 1]]
                        before = sum(parts) if all(x is not None for x in parts) else None
                    if total is not None and before is not None:
                        v = total - before
                if v is not None:
                    out[(q, f)] = round(v, 4)
    return out


def _read_for(d: Doc, q: date, annual, existing, labels, fye) -> Reading:
    _, fy = sk.fiscal_quarter(q, fye)
    prior_ye = sk._month_end(fy - 1, fye.month)
    known_q = {f: v for (p, f), v in existing.items() if p == q}
    prior = {f: by[prior_ye] for f, by in annual.items() if prior_ye in by}
    return read(d.tables, q, known_q, prior, labels)


def prove(docs: list[Doc], annual: dict[str, dict[date, float]],
          existing: dict[tuple[date, str], float], fye: date) -> dict[tuple[date, str], float]:
    """Every (quarter, field) a company's 6-Ks and 20-F prove, in the release's
    currency, not already in `existing`."""
    labels = learn([d.tables for d in docs], annual)
    if not labels:
        return {}
    own: dict[date, list[Reading]] = {}
    later: dict[date, list[tuple[date, Reading]]] = {}
    proven_qs = sorted({p for p, f in existing if f == "revenue"})
    for d in docs:
        q = sk.reported_period(d.filed, fye)
        own.setdefault(q, []).append(_read_for(d, q, annual, existing, labels, fye))
        # The year-ago column of a later release: where a quarter's own
        # release cannot be anchored because the company has since restated it.
        for p in proven_qs:
            if p < q and 360 <= (q - p).days <= 370:
                later.setdefault(p, []).append((d.filed, _read_for(d, p, annual, existing, labels, fye)))
    merged = {"flows": {}, "ytd": {}, "balance": {}}
    for q in set(own) | set(later):
        for part, into in merged.items():
            values: dict[str, set[float]] = {}
            for r in own.get(q, []):
                for f, v in getattr(r, part).items():
                    values.setdefault(f, set()).add(v)
            got = {f: vs.pop() for f, vs in values.items() if len(vs) == 1}
            # Where its own documents gave nothing, the latest restatement.
            for _, r in sorted(later.get(q, []), key=lambda x: x[0]):
                for f, v in getattr(r, part).items():
                    if f not in values:
                        got[f] = v
            into[q] = got
    return assemble(merged["flows"], merged["ytd"], merged["balance"], annual, existing, fye)


# ---------------------------------------------------------------- network / db


def _rate(fx, ccy: str, q: date, fld: str) -> float | None:  # pragma: no cover - db
    """USD per unit of `ccy` for `fld` at `q`: closing for a balance, the
    quarter's average for a flow; 1.0 for a share count."""
    stmt, unit = kinds()[fld]
    if unit == "shares":
        return 1.0
    start = None if stmt == "balance" else (q - timedelta(days=91)).isoformat()
    conv = fx.to_usd(1.0, ccy, q.isoformat(), start)
    return conv[1] if conv and conv[1] else None


def _filed(ch, symbol: str):  # pragma: no cover - db
    """(annual {field: {end: usd}}, annual sources {(end, field): (tag, filed)},
    quarterly {(end, field): usd})."""
    annual: dict[str, dict[date, float]] = {}
    source: dict[tuple[date, str], tuple[str, date]] = {}
    quarterly: dict[tuple[date, str], float] = {}
    rows = ch.query(
        "SELECT period_type, field, period_end, argMax(value, filed), argMax(tag, filed), max(filed) "
        "FROM financials_std FINAL WHERE symbol = {s:String} AND period_type IN ('annual', 'quarterly') "
        "AND field IN {f:Array(String)} GROUP BY period_type, field, period_end",
        parameters={"s": symbol, "f": list(kinds())}).result_rows
    for ptype, fld, pe, v, tag, filed in rows:
        if ptype == "annual":
            annual.setdefault(fld, {})[pe] = v
            source[(pe, fld)] = (tag, filed)
        else:
            quarterly[(pe, fld)] = v
    return annual, source, quarterly


def company(ch, fx, symbol: str, cik: int, data_dir: str | None = None,
            today: date | None = None):  # pragma: no cover - network
    """({(quarter, field): usd}, {(quarter, field): (tag, filed)}, fye) for
    everything the company's 6-Ks prove beyond what is on file."""
    today = today or date.today()
    raw = sk.results_documents(cik, today - timedelta(days=sk.LOOKBACK_DAYS), data_dir)
    annual_usd, annual_src, quarterly_usd = _filed(ch, symbol)
    fyes = sorted({pe for by in annual_usd.values() for pe in by})
    if not raw or not fyes or sk.quarter_ends(fyes[-1]) is None:
        return {}, {}, None
    fye = fyes[-1]
    docs = [Doc(d["accession"], d["filed"], sk.tables_of(d["html"])) for d in raw]
    ccys = [c for c in (sk.currency_of(re.sub(r"<[^>]+>", " ", d["html"])) for d in raw) if c]
    detected = max(set(ccys), key=ccys.count) if ccys else "USD"
    for ccy in dict.fromkeys([detected, "USD"]):
        def local(v: float, q: date, f: str, ccy: str = ccy) -> float | None:
            r = _rate(fx, ccy, q, f)
            return v / r if r else None

        annual = {f: {pe: x for pe, v in by.items() if (x := local(v, pe, f)) is not None}
                  for f, by in annual_usd.items() if f in kinds()}
        existing = {k: x for k, v in quarterly_usd.items() if (x := local(v, k[0], k[1])) is not None}
        proven = prove(docs, annual, existing, fye)
        if not proven:
            continue
        out, src = {}, {}
        by_q = {}
        for d in docs:
            q = sk.reported_period(d.filed, fye)
            if q not in by_q or d.filed < by_q[q][1]:
                by_q[q] = (f"6-K:{d.accession}", d.filed)
        for (q, f), v in proven.items():
            r = _rate(fx, ccy, q, f)
            origin = annual_src.get((q, f)) if q in {pe for by in annual.values() for pe in by} else None
            origin = origin or by_q.get(q)
            if r is None or origin is None:
                continue
            out[(q, f)] = v * r
            src[(q, f)] = origin
        return out, src, fye
    return {}, {}, None


def rows(proven: dict[tuple[date, str], float], source: dict[tuple[date, str], tuple[str, date]],
         symbol: str, cik: int, fye: date) -> list[dict]:
    """financials_std rows: quarterly, in USD, tagged with where each came from."""
    out = []
    for (q, f), v in sorted(proven.items()):
        tag, filed = source[(q, f)]
        fq, fy = sk.fiscal_quarter(q, fye)
        out.append({"cik": cik, "symbol": symbol, "field": f, "statement": kinds()[f][0],
                    "period_end": q.isoformat(), "period_type": "quarterly", "fy": fy, "fp": f"Q{fq}",
                    "filed": filed.isoformat(), "first_filed": filed.isoformat(),
                    "value": float(v), "tag": tag, "tag_rank": 0})
    return out


def ingest(ch, fx, symbol: str, cik: int, data_dir: str, as_of: str) -> int:  # pragma: no cover - network
    """Read a company's 6-K statements, write what is new, load it."""
    from pathlib import Path

    import polars as pl

    from src.load import clickhouse

    proven, source, fye = company(ch, fx, symbol, cik, data_dir=data_dir)
    if not proven:
        return 0
    out = rows(proven, source, symbol, cik, fye)
    part = f"{as_of}-sixk-stmts-{cik}"
    d = Path(data_dir) / "silver" / "financials_std" / f"dt={part}"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"part-{time.time_ns()}.parquet"
    pl.DataFrame(out).write_parquet(path)
    clickhouse.load(ch, "financials_std", part, files=[path])
    return len(out)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import os
    import sys
    from datetime import UTC, datetime

    from src.cli import _ch_client
    from src.transform.fx import load_from_clickhouse

    ch = _ch_client()
    fx = load_from_clickhouse(ch)
    today = datetime.now(UTC).date().isoformat()
    data_dir = os.environ.get("DATA_DIR", "./data")
    ciks = sk._ciks()
    targets = sys.argv[1:] or [s for (s,) in ch.query(sk.TARGETS_SQL).result_rows]
    total = 0
    for sym in targets:
        if sym not in ciks:
            continue
        try:
            n = ingest(ch, fx, sym, ciks[sym], data_dir, today)
        except Exception as exc:  # noqa: BLE001 - one company is not the run
            print(f"[sixk-stmts] {sym}: {str(exc)[:160]}", flush=True)
            continue
        if n:
            print(f"[sixk-stmts] {sym}: {n} rows", flush=True)
        total += n
    print(f"rows: {total}")
