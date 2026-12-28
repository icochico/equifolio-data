"""What each 13F portfolio returned: `investor_securities`, `investor_curve`,
`investor_summary`.

A filing says what a manager held on the last day of a quarter. The portfolio
is taken to be held unchanged from there to the next quarter's end, and the
quarters are chained. That is an estimate of the long US stocks a manager
reported, not the fund's own return: shorts, options, bonds, cash, foreign
listings, fees and trades inside a quarter are not in a 13F.

Prices are checked before they are used. For each security and quarter the
filers' own valuations (value over shares, the middle one) say how much it
moved, and the market data must agree; where it does not, or where there is
none because the company is gone, the filings' move is used. What neither can
price is left out, and a manager with too much left out gets no return.
"""
from __future__ import annotations

import sys
from datetime import UTC, date, datetime, timedelta

import numpy as np

from src.investors.positions import FIRST

#: How long after a quarter's end the filings are due.
DEADLINE_DAYS = 45
#: The share of a portfolio, by value, that must be priced in every quarter.
MIN_COVERED = 0.85
#: How far a market move may sit from the filings' move and still be the same.
AGREE = 0.10
#: Splits considered: whole ratios either way, and three for two.
RATIOS = np.array(sorted({float(n) for n in range(2, 101)} | {1 / n for n in range(2, 101)} | {1.0, 1.5, 2 / 3}))


def snap(ratio: np.ndarray) -> np.ndarray:
    """The split nearest a ratio, or 1 when none is within 4%. Pure."""
    r = np.where(np.isfinite(ratio) & (ratio > 0), ratio, 1.0)
    near = RATIOS[np.abs(np.log(r)[:, None] - np.log(RATIOS)[None, :]).argmin(axis=1)]
    return np.where(np.abs(np.log(r / near)) <= 0.04, near, 1.0)


def moves(px0, px1, held_ratio, close0, close1, filers=None):
    """How each security moved between two quarters' ends: (split, move, basis).

    `held_ratio` is the middle holder's shares after over before, which is the
    split when there was one: most holders do not trade. `filers` is how many
    priced it at both ends; a move only filings know needs three of them. Pure.
    """
    px0, px1, held_ratio, close0, close1 = (np.asarray(a, dtype=float) for a in (px0, px1, held_ratio, close0, close1))
    with np.errstate(divide="ignore", invalid="ignore"):
        raw, market = px1 / px0, close1 / close0
        priced = np.isfinite(raw) & (raw > 0)
        quoted = np.isfinite(market) & (market > 0)
        target = np.where(quoted, market, 1.0)
        options = np.stack([np.ones_like(raw), snap(held_ratio), np.where(quoted, snap(market / raw), 1.0)])
        miss = np.abs(np.log(raw * options / target))
        # A split must earn its place: without a quote, the shares held say so.
        miss[1:] += 0.02
        split = np.where(priced, np.take_along_axis(options, np.nan_to_num(miss, nan=9.0).argmin(axis=0)[None], 0)[0], 1.0)
        move = np.where(priced, raw * split, 0.0)
        off = move / market
        same = priced & quoted & (np.abs(off - 1) <= AGREE)
        # A spin-off: the market data counts what was handed out, the filings
        # only the shares that remain.
        spun = priced & quoted & (off > 0.5) & (off < 1) & ~same & (np.abs(held_ratio - 1) < 0.05)
        # A quote not adjusted for a split its holders plainly went through.
        told = snap(held_ratio)
        missed = priced & (split == 1) & (told != 1) & (np.abs(np.log(raw)) > 0.7) & (np.abs(np.log(raw * told)) < 0.7)
    split, move = np.where(missed, told, split), np.where(missed, raw * told, move)
    same, spun = same & ~missed, spun & ~missed
    few = np.zeros(len(move), bool) if filers is None else np.asarray(filers) < 3
    wild = priced & ~(same | spun) & ((move > 3) | (move < 0.2) | few)
    # Nobody reports it any more but it still trades: what it did since is
    # known, and leaving it out would hide the stocks everyone gave up on.
    with np.errstate(divide="ignore", invalid="ignore"):
        alone = ~priced & quoted & (np.abs(px0 / close0 - 1) <= AGREE)
    basis = np.where(same | spun, "market", np.where(priced & ~wild, "filings", np.where(alone, "quote", "gone")))
    return split, np.where(basis == "gone", 0.0, np.where(alone, market, move)), basis


def believable(value, shares, px) -> np.ndarray:
    """Positions priced within half of what other filers put on the same
    security. The rest mistake a unit or a share count. Pure."""
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.abs(np.log(value / shares / px)) <= np.log(1.5)


def portfolio_growth(holder, sec, value, growth: np.ndarray, known: np.ndarray, n: int):
    """Each holder's growth to each date, over the part of it that is known,
    and how large that part is. `growth` is securities by dates, `known` is by
    position. Pure."""
    total = np.bincount(holder, value, n)
    ok = known
    base = np.bincount(holder[ok], value[ok], n)
    out = np.empty((n, growth.shape[1]))
    with np.errstate(divide="ignore", invalid="ignore"):
        for j in range(growth.shape[1]):
            out[:, j] = np.bincount(holder[ok], value[ok] * growth[sec[ok], j], n) / base
        return out, np.where(total > 0, base / total, 0.0)


def years_back(d: date, n: int) -> date:
    try:
        return d.replace(year=d.year - n)
    except ValueError:
        return d.replace(year=d.year - n, day=28)


def half_year_back(d: date) -> date:
    """The same day six months earlier, or that month's last."""
    y, m = (d.year, d.month - 6) if d.month > 6 else (d.year - 1, d.month + 6)
    last = date(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)
    return min(last, last.replace(day=min(d.day, last.day)))


def grid(first: date, as_of: date) -> list[date]:
    """The dates a curve is drawn at: month ends, filing deadlines, today, and
    where the six month and the one, three and five year returns start."""
    out = {as_of, half_year_back(as_of), *(d for n in (1, 3, 5) if (d := years_back(as_of, n)) >= first)}
    d = date(first.year, first.month, 1)
    while d <= as_of:
        nxt = date(d.year + d.month // 12, d.month % 12 + 1, 1)
        out.add(nxt - timedelta(days=1))
        d = nxt
    out |= {d + timedelta(days=DEADLINE_DAYS) for d in list(out) if (d + timedelta(days=1)).month in (1, 4, 7, 10)
            and (d + timedelta(days=1)).day == 1}
    return sorted(d for d in out if first <= d <= as_of)


def chain(legs: list[tuple[date, date, np.ndarray, np.ndarray]], dates: list[date], n: int) -> np.ndarray:
    """Join quarters into one curve per holder, 100 at its first date.

    A leg is (from, to, growth at each date between, whether usable). A holder with no
    usable leg breaks: its curve starts again at the next one. Pure.
    """
    at = {d: i for i, d in enumerate(dates)}
    curve = np.full((n, len(dates)), np.nan)
    level = np.full(n, np.nan)
    for start, end, growth, ok in legs:
        i, j = at[start], at[end]
        curve[~ok, i + 1:] = np.nan
        begun = ok & np.isnan(level)
        curve[begun, :i] = np.nan
        level = np.where(ok, np.where(np.isnan(level), 100.0, level), np.nan)
        curve[:, i] = np.where(ok, level, curve[:, i])
        with np.errstate(invalid="ignore", divide="ignore"):
            rel = growth / growth[:, :1]
        curve[:, i:j + 1] = np.where(ok[:, None], level[:, None] * rel, curve[:, i:j + 1])
        level = np.where(ok, curve[:, j], np.nan)
    # Only the unbroken run up to the last date is a track record.
    for k in range(len(dates) - 2, -1, -1):
        curve[np.isnan(curve[:, k + 1]), k] = np.nan
    return curve


# --- loading ------------------------------------------------------------------

def _closes(ch, symbols: list[str], dates: list[date]):
    """close and dividend-adjusted close of each symbol on or just before each
    date: two arrays, symbols by dates."""
    import polars as pl

    q = ("SELECT symbol, d, argMax(close, dt) c, argMax(adj_close, dt) a FROM ("
         "SELECT symbol, dt, close, adj_close, arrayJoin(arrayFilter(x -> x >= dt AND x < dt + 8, {ds:Array(Date)})) d "
         "FROM eod_bars FINAL WHERE dt >= {f:Date} AND close > 0 AND adj_close > 0) GROUP BY symbol, d")
    df = pl.from_arrow(ch.query_arrow(q, parameters={"ds": dates, "f": dates[0] - timedelta(days=8)},
                                      use_strings=True))
    si, di = {s: i for i, s in enumerate(symbols)}, {d: i for i, d in enumerate(dates)}
    close = np.full((len(symbols), len(dates)), np.nan)
    adj = close.copy()
    epoch = date(1970, 1, 1)
    day = [d if isinstance(d, date) else epoch + timedelta(days=int(d)) for d in df["d"].to_list()]
    rows = [(si[s], di[d], c, a) for s, d, c, a in zip(df["symbol"].to_list(), day, df["c"], df["a"], strict=True) if s in si]
    r, k, c, a = (np.array(x) for x in zip(*rows, strict=True))
    close[r, k], adj[r, k] = c, a
    return close, adj


def aliases() -> dict[int, int]:
    """Older filer numbers of a manager that files under a new one now."""
    from src.investors.roster import roster

    return {old: i["ciks"][0] for i in roster() for old in i.get("ciks", [])[1:]}


def _load(ch, period: date, alias: dict[int, int]):
    import polars as pl

    df = pl.from_arrow(ch.query_arrow(
        "SELECT holder_cik, cusip, symbol, issuer, shares, value, filed, holder_name FROM investor_positions WHERE period_end = {p:Date} AND value > 0",
        parameters={"p": period}, use_strings=True))
    df = df.with_columns(pl.col("holder_cik").cast(pl.Int64).alias("filer"),
                         pl.col("cusip").cast(pl.Utf8).str.to_uppercase(),
                         *[pl.col(c).cast(pl.Utf8) for c in ("symbol", "issuer", "holder_name")])
    df = df.with_columns(pl.col("filer").replace(alias).alias("holder_cik"))
    return larger_report(df).drop("filer")


def larger_report(df):
    """Where a manager reports under two numbers in one quarter, the larger
    report: the other is a part of the business. Pure."""
    import polars as pl

    by = [c for c in ("holder_cik", "period_end") if c in df.columns]
    total = df.group_by(*by, "filer").agg(pl.col("value").sum().alias("_sum"))
    best = total.sort("_sum", descending=True).group_by(by, maintain_order=True).first().select(*by, "filer")
    return df.join(best, on=[*by, "filer"], how="semi")


class _Frames:
    """Each quarter's positions, on disk: five years of them do not fit in the
    scheduler's memory, and no step needs more than two at once."""

    def __init__(self, folder: str):
        self.folder = folder

    def __getitem__(self, period: date):
        """What the sums need; the names stay on disk."""
        return self.read(period, ["holder_cik", "cusip", "symbol", "shares", "value"])

    def read(self, period: date, columns: list[str] | None = None):
        import polars as pl

        return pl.read_parquet(f"{self.folder}/{period}.parquet", columns=columns, memory_map=False)

    def __setitem__(self, period: date, df) -> None:
        df.write_parquet(f"{self.folder}/{period}.parquet", compression="lz4")


def compute(ch) -> int:
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        return _compute(ch, _Frames(folder), folder)


def _compute(ch, frames: _Frames, folder: str) -> int:
    import os

    import polars as pl

    alias = aliases()
    ends = [r[0] for r in ch.query("SELECT DISTINCT period_end FROM investor_positions WHERE period_end >= {f:Date} "
                                   "ORDER BY 1", parameters={"f": FIRST}).result_rows]
    # A new quarter counts once a fifth of the managers have reported it.
    n_by = dict(ch.query("SELECT period_end, uniqExact(holder_cik) FROM investor_positions GROUP BY 1").result_rows)
    if len(ends) > 1 and n_by[ends[-1]] < n_by[ends[-2]] / 5:
        ends.pop()
    as_of = ch.query("SELECT max(dt) FROM (SELECT dt, count() n FROM eod_bars WHERE dt > today() - 15 AND symbol IN "
                     "('SPY','AAPL','MSFT','KO','XOM') GROUP BY dt HAVING n >= 5)").result_rows[0][0]
    dates = grid(ends[0], as_of)
    di = {d: i for i, d in enumerate(dates)}

    # Securities and their prices, quarter by quarter.
    meds = []
    for p in ends:
        df = _load(ch, p, alias)
        frames[p] = df
        meds.append(df.group_by("cusip").agg((pl.col("value") / pl.col("shares")).median().alias("px"), pl.len().alias("n"),
                                             pl.col("symbol").first()))
    cusips = sorted(set().union(*(m["cusip"].to_list() for m in meds)))
    ci = {c: i for i, c in enumerate(cusips)}
    S, T = len(cusips), len(ends)
    px, filers, symbol = np.full((S, T), np.nan), np.zeros((S, T), int), np.array([""] * S, dtype=object)
    for t, m in enumerate(meds):
        i = np.array([ci[c] for c in m["cusip"].to_list()])
        px[i, t], filers[i, t] = m["px"].to_numpy(), m["n"].to_numpy()
        for k, s in zip(i, m["symbol"].to_list(), strict=True):
            symbol[k] = s or symbol[k]
    symbols = sorted({s for s in symbol if s})
    close, adj = _closes(ch, symbols, dates)
    row = {s: i for i, s in enumerate(symbols)}
    of = np.array([row.get(s, -1) for s in symbol])
    blank = np.full((1, len(dates)), np.nan)
    close, adj = np.vstack([close, blank])[of], np.vstack([adj, blank])[of]

    # Within each quarter, every security's growth from the quarter's end.
    growth, known, sec_rows = [], [], []
    for t, p in enumerate(ends):
        a = di[p]
        if t + 1 < T:
            b = di[ends[t + 1]]
            few = ["holder_cik", "cusip", "shares"]
            pair = frames.read(p, few).join(frames.read(ends[t + 1], few), on=["holder_cik", "cusip"], suffix="1").group_by("cusip").agg(
                (pl.col("shares1") / pl.col("shares")).median().alias("r"), pl.len().alias("k")).filter(pl.col("k") >= 3)
            ratio = np.ones(S)
            ratio[[ci[c] for c in pair["cusip"].to_list()]] = pair["r"].to_numpy()
            split, move, basis = moves(px[:, t], px[:, t + 1], ratio, close[:, a], close[:, b],
                                       np.minimum(filers[:, t], filers[:, t + 1]))
        else:
            b = len(dates) - 1
            split, move = np.ones(S), np.zeros(S)
            with np.errstate(invalid="ignore"):
                same = np.abs(px[:, t] / close[:, a] - 1) <= AGREE
            basis = np.where(same & np.isfinite(adj[:, b]), "market", "gone")
        g = np.ones((S, b - a + 1))
        m = np.isin(basis, ("market", "quote"))
        with np.errstate(invalid="ignore", divide="ignore"):
            path = adj[:, a:b + 1] / adj[:, a:a + 1]
        # A day without a price keeps the last one.
        for j in range(1, path.shape[1]):
            path[:, j] = np.where(np.isfinite(path[:, j]), path[:, j], path[:, j - 1])
        g[m] = path[m]
        f = basis == "filings"
        share = np.array([(d - p).days for d in dates[a:b + 1]]) / max(1, (dates[b] - p).days)
        g[f] = np.power(move[f][:, None], share[None, :])
        growth.append(np.where(np.isfinite(g), g, 1.0))
        known.append((basis != "gone") & np.isfinite(px[:, t]))
        here = np.isfinite(px[:, t])
        sec_rows.append(pl.DataFrame({
            "period_end": [p] * int(here.sum()), "cusip": np.array(cusips)[here].tolist(), "symbol": symbol[here].tolist(),
            "px": px[here, t], "filers": filers[here, t], "split": split[here], "move": move[here],
            "basis": (np.where(basis == "gone", "open", basis) if t + 1 == T else basis)[here].tolist()}))

    # A manager yet to report the newest quarter is still holding the last one.
    reported = _Frames(f"{folder}/reported")
    os.makedirs(reported.folder)
    for p in ends:
        os.link(f"{folder}/{p}.parquet", f"{reported.folder}/{p}.parquet")
    if T > 1:
        late = frames.read(ends[-2]).join(frames[ends[-1]].select("holder_cik").unique(), on="holder_cik", how="anti").join(
            sec_rows[-2].select("cusip", "split", "move").filter(pl.col("move") > 0), on="cusip").with_columns(
            pl.col("shares") * pl.col("split"), pl.col("value") * pl.col("move"))
        if as_of <= ends[-1] + timedelta(days=DEADLINE_DAYS + 15):
            newest = frames.read(ends[-1])
            # `reported` shares the file: leave it as it is and write another.
            os.unlink(f"{folder}/{ends[-1]}.parquet")
            frames[ends[-1]] = pl.concat([newest, late.select(newest.columns)])

    # Portfolios.
    order = np.array(sorted(set().union(*(frames[p]["holder_cik"].unique().to_list() for p in ends))))
    H = len(order)
    legs, copied = [], []
    covered = np.full(H, np.nan)
    for t, p in enumerate(ends):
        f = frames[p]
        h = np.searchsorted(order, f["holder_cik"].to_numpy())
        s = np.array([ci[c] for c in f["cusip"].to_list()])
        v = f["value"].to_numpy()
        sure = known[t][s] & believable(v, f["shares"].to_numpy(), px[s, t])
        g, cov = portfolio_growth(h, s, v, growth[t], sure, H)
        ok = cov >= MIN_COVERED
        covered = np.where(cov > 0, cov, covered)
        legs.append((p, ends[t + 1] if t + 1 < T else as_of, g, ok))
        due = p + timedelta(days=DEADLINE_DAYS)
        if due >= as_of:
            continue
        # A reader of the filing holds it from the day it was due to the day
        # the next one is.
        nxt, run = as_of, growth[t]
        if t + 1 < T:
            nxt = min(ends[t + 1] + timedelta(days=DEADLINE_DAYS), as_of)
            run = np.hstack([run, run[:, -1:] * growth[t + 1][:, 1:di[nxt] - di[ends[t + 1]] + 1]])
        g, _ = portfolio_growth(h, s, v, run, sure, H)
        copied.append((due, nxt, g[:, di[due] - di[p]:], ok))
    held, copy = chain(legs, dates, H), chain(copied, dates, H)
    summary = _summary(reported, ends, sec_rows, dict(zip(order.tolist(), covered.tolist(), strict=True)))
    return _store(ch, dates, order, held, copy, summary, sec_rows, as_of)


def _batches(ciks: list[int], n: int = 1500) -> list[list[int]]:
    ciks = sorted(ciks)
    return [ciks[i:i + n] for i in range(0, len(ciks), n)]


def _summary(frames, ends, sec_rows, covered: dict[int, float]):
    """Each manager's latest filing against the one before it."""
    import polars as pl

    from src.investors.changes import changes, summarise

    seen: dict[int, list[date]] = {}
    count: dict[int, dict[date, int]] = {}
    for p in ends:
        for cik, n in frames.read(p, ["holder_cik"]).group_by("holder_cik").len().iter_rows():
            seen.setdefault(cik, []).append(p)
            count.setdefault(cik, {})[p] = n
    out = []
    for t, p, some in ((t, p, some) for t, p in enumerate(ends)
                       for some in _batches([c for c, ps in seen.items() if ps[-1] == p])):
        cur = frames.read(p).filter(pl.col("holder_cik").is_in(some))
        prev = frames.read(ends[t - 1]).filter(pl.col("holder_cik").is_in(some)) if t else cur.head(0)
        before = sec_rows[t - 1] if t else sec_rows[0].head(0)
        moved = summarise(changes(prev, cur, before, sec_rows[t]))
        top = (cur.group_by("holder_cik", pl.when(pl.col("symbol") != "").then("symbol").otherwise("cusip").alias("key"))
               .agg(pl.col("symbol").first(), pl.col("issuer").first(), pl.col("value").sum())
               .with_columns((pl.col("value") / pl.col("value").sum().over("holder_cik") * 100).alias("w"))
               .sort("value", descending=True).group_by("holder_cik", maintain_order=True)
               .agg(pl.len().alias("positions"), pl.col("w").head(10).sum().alias("top10_pct"),
                    pl.struct(pl.col("symbol").alias("1"), pl.col("issuer").alias("2"), pl.col("w").alias("3")).head(5).alias("top")))
        named = cur.group_by("holder_cik").agg(pl.col("holder_name").first().alias("name"), pl.col("filed").max())
        out.append(moved.join(top, on="holder_cik").join(named, on="holder_cik").with_columns(pl.lit(p).alias("period_end")))
    df = pl.concat(out)
    ciks = df["holder_cik"].to_list()
    prior = [seen[c][-2] if len(seen[c]) > 1 else None for c in ciks]
    # Compared only with the quarter just before; a gap is not a quarter's trades.
    at = {p: i for i, p in enumerate(ends)}
    near = [q is not None and at[seen[c][-1]] - at[q] == 1 for c, q in zip(ciks, prior, strict=True)]
    df = df.with_columns(
        pl.Series("prior_period", [q if n else None for q, n in zip(prior, near, strict=True)], dtype=pl.Date),
        pl.Series("_near", near), pl.Series("first_period", [seen[c][0] for c in ciks]),
        pl.Series("quarters", [len(seen[c]) for c in ciks]),
        pl.Series("min_positions", [min(list(count[c].values())[-5:]) for c in ciks]),
        pl.Series("covered", [covered.get(c, 0.0) for c in ciks]))
    return df.with_columns(
        *[pl.when("_near").then(c).alias(c) for c in ("value_prior", "turnover_pct")],
        *[pl.when("_near").then(c).otherwise(0).alias(c) for c in ("new_count", "added_count", "trimmed_count", "sold_count")])


def _ret(curve: np.ndarray, dates: list[date], start: date) -> np.ndarray:
    if start not in dates:
        return np.full(len(curve), np.nan)
    with np.errstate(invalid="ignore"):
        return (curve[:, -1] / curve[:, dates.index(start)] - 1) * 100


def drawdown(curve: np.ndarray) -> np.ndarray:
    """The worst fall from a peak along each row, in percent. Pure."""
    with np.errstate(invalid="ignore"):
        return np.nanmin(np.where(np.isnan(curve), 0.0, curve / np.fmax.accumulate(curve, axis=1) - 1), axis=1) * 100


def _replace(ch, table: str, frame) -> None:
    """The whole table at once: readers see the old one until the new is full."""
    new = f"{table}__new"
    ch.command(f"DROP TABLE IF EXISTS {new}")
    ch.command(f"CREATE TABLE {new} AS {table}")
    ch.insert_arrow(new, frame.to_arrow())
    ch.command(f"EXCHANGE TABLES {new} AND {table}")
    ch.command(f"DROP TABLE {new}")


def _store(ch, dates, order, held, copy, summary, sec_rows, as_of) -> int:
    import polars as pl

    def col(a):
        return pl.Series(a).fill_nan(None)

    month_end = [i for i, d in enumerate(dates) if (d + timedelta(days=1)).day == 1 or i == len(dates) - 1]
    y = {n: years_back(as_of, n) for n in (1, 3, 5)}
    # The curve also has the days the returns are measured from, so the two agree.
    starts = {*y.values(), half_year_back(as_of)}
    drawn = [i for i, d in enumerate(dates) if i in set(month_end) or d in starts]
    hh, dd = np.nonzero(np.isfinite(held[:, drawn]))
    k = np.array(drawn)[dd]
    curve = pl.DataFrame({"holder_cik": order[hh], "dt": [dates[i] for i in k], "held": held[hh, k],
                          "copied": col(copy[hh, k])}).with_columns(pl.col("holder_cik").cast(pl.UInt64))
    rets = {f"ret_{n}y": _ret(held, dates, y[n]) for n in y} | {f"copied_{n}y": _ret(copy, dates, y[n]) for n in y}
    rets["ret_ytd"] = _ret(held, dates, date(as_of.year - 1, 12, 31))
    three = [i for i in month_end if dates[i] >= y[3]]
    fall = np.where(np.isfinite(held[:, three[0]]), drawdown(held[:, three]), np.nan)
    at = np.searchsorted(order, summary["holder_cik"].to_numpy())
    summary = summary.with_columns(
        *[col(v[at]).alias(name) for name, v in rets.items()], col(fall[at]).alias("drawdown"),
        pl.lit(as_of).alias("as_of"), pl.lit(datetime.now(UTC).replace(tzinfo=None, microsecond=0)).alias("computed_at"))
    cols = [r[0] for r in ch.query("SELECT name FROM system.columns WHERE database = currentDatabase() AND "
                                   "table = 'investor_summary' ORDER BY position").result_rows]
    _replace(ch, "investor_securities", pl.concat(sec_rows))
    _replace(ch, "investor_curve", curve)
    _replace(ch, "investor_summary", summary.select(cols))
    return len(summary)


def main() -> int:  # pragma: no cover - operator entry point
    from src.cli import _ch_client

    print("holders", compute(_ch_client()))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
