"""Issuers whose listed classes are not worth one another share for share.

A cover count is the sum over an issuer's classes, and one share of each is
mostly worth one of the other. Berkshire's is not: a Class A share converts
into 1,500 of Class B. Added one for one, its 480,476 A and 1,403,805,594 B
shares priced the whole company at 1.40bn B shares, $826bn, where they are
2.12bn: a third too low, with every multiple built on it. At A's price the
same count made $1.05 quadrillion.

The table is curated, each ratio from the filings themselves (Berkshire's 10-K:
"each share of Class A common stock is convertible, at the option of the
holder, into 1,500 shares of Class B"). Never infer one from prices or counts.

`financials_std` and `class_shares` keep what was filed. `own_value` puts it on
the class being priced as it is read, wherever a market value or a per-share
figure is built. 13F ownership takes the filed counts: a class's holdings over
that class's own shares.
"""
from __future__ import annotations

from typing import NamedTuple


class Issuer(NamedTuple):
    #: Listed class -> how many of the smallest class one share is.
    units: dict[str, float]
    #: The class its undimensioned EPS and weighted counts are per: Berkshire's
    #: income statement leads with "average equivalent Class A shares".
    stated_per: str
    #: A weighted count below this is in `stated_per` shares; from there to
    #: `smallest_from` it is one the normalizer took to be in thousands beside
    #: the cover's billions (1,438,223 read as 1,438,223,000); above, it is in
    #: shares of the smallest class. Berkshire's have run from 1.65m down to
    #: 1.42m Class A, so from 2.5bn to 2.1bn Class B.
    in_thousands_from: float
    smallest_from: float
    #: An EPS under this, either sign, is per share of the smallest class:
    #: Berkshire's best year came to $45 a Class B share.
    eps_smallest_below: float
    #: (cover date, shares by class) from one cover, for a database the cover
    #: parser has not filled (`with_covers`).
    cover: tuple[str, dict[str, float]]


ISSUERS: dict[int, Issuer] = {
    1067983: Issuer(units={"BRK-A": 1500.0, "BRK-B": 1.0}, stated_per="BRK-A",
                    in_thousands_from=1e7, smallest_from=1.9e9, eps_smallest_below=100.0,
                    cover=("2026-10-28", {"BRK-A": 480_476.0, "BRK-B": 1_403_805_594.0})),
}

_BY_SYMBOL = {s: i for i in ISSUERS.values() for s in i.units}


def converts(symbol: str) -> bool:
    return symbol.upper() in _BY_SYMBOL


def stated_shares_per(symbol: str) -> float:
    """Shares of the class the filings' per-share figures are stated for in one
    share of `symbol`: 1/1500 for BRK-B. 1 for everyone else."""
    i = _BY_SYMBOL.get(symbol.upper())
    return i.units[symbol.upper()] / i.units[i.stated_per] if i else 1.0


def _in(symbols) -> str:
    return "(" + ", ".join(f"'{s}'" for s in sorted(symbols)) + ")"


def _unit(i: Issuer) -> str:
    return "multiIf(" + ", ".join(f"symbol = '{s}', {u!r}" for s, u in sorted(i.units.items())) + ", 1.)"


def _weights(covers: list[tuple[str, float]]) -> str:
    return "[" + ", ".join(f"(toDate('{d}'), {w!r})" for d, w in covers) + "]"


def _curated(i: Issuer) -> tuple[str, float]:
    day, shares = i.cover
    return day, sum(n * i.units[s] for s, n in shares.items()) / sum(shares.values())


def _filed_sql(i: Issuer) -> str:
    """(as_of, w) for each cover naming every class: the smallest-class shares
    behind one share of the filed total."""
    return (f"SELECT as_of, sum(n * {_unit(i)}) / sum(n) AS w FROM ("
            "SELECT symbol, as_of, argMax(shares, filed) AS n FROM class_shares "
            f"WHERE symbol IN {_in(i.units)} AND shares > 0 GROUP BY symbol, as_of) "
            f"GROUP BY as_of HAVING count() = {len(i.units)}")


def own_value() -> str:
    """`value` of a `financials_std` row (its symbol, field and period_end in
    scope), a share count or per-share figure put on the row's own class.

    A cover count is weighed by the class counts of the nearest cover: A shares
    are converted into B a few percent a year, never by the quarter."""
    cases = []
    for i in ISSUERS.values():
        unit, stated = _unit(i), i.units[i.stated_per]
        weight = f"arraySort(x -> abs(dateDiff('day', x.1, period_end)), {_weights([_curated(i)])})[1].2"
        cases.append(
            f"symbol IN {_in(i.units)}, multiIf("
            f"field = 'shares_outstanding', value * {weight} / {unit}, "
            f"field IN ('shares_diluted', 'shares_basic', 'shares_convertible'), "
            f"multiIf(value < {i.in_thousands_from!r}, value * {stated!r}, "
            f"value < {i.smallest_from!r}, value / 1000 * {stated!r}, value) / {unit}, "
            f"field IN ('eps_diluted', 'eps_basic'), "
            f"if(abs(value) < {i.eps_smallest_below!r}, value, value / {stated!r}) * {unit}, value)")
    return "multiIf(" + ", ".join(cases) + ", value)"


def from_table(sql: str) -> str:
    """`sql` with `own_value`'s curated cover joined by those in `class_shares`,
    read when it runs. For a query naming one of these companies."""
    for i in ISSUERS.values():
        curated = _weights([_curated(i)])
        sql = sql.replace(curated, f"arrayConcat({curated}, "
                                   f"(SELECT groupArray((as_of, w)) FROM ({_filed_sql(i)})))")
    return sql


def with_covers(client, sql: str) -> str:
    """`from_table`, for the universe's queries and views: the covers are read
    now and written in, so no other company's figures depend on that table."""
    for i in ISSUERS.values():
        curated = _weights([_curated(i)])
        if curated not in sql:
            continue
        found = client.query("EXISTS TABLE class_shares").result_rows
        if not found or str(found[0][0]).strip() != "1":
            continue
        rows = client.query(_filed_sql(i)).result_rows
        filed = [(str(d)[:10], float(w)) for d, w in rows]
        sql = sql.replace(curated, _weights(sorted({**dict([_curated(i)]), **dict(filed)}.items())))
    return sql


def converted_close_sql(closes: str, rank: float) -> str:
    """(symbol, dt, close, source, rank) for a class whose shares convert into
    the smallest one's: that class's IEX close times the ratio, from `closes`
    (symbol, pdt, pclose). IEX does not quote Berkshire's Class A, whose own last
    resellable price is a 13F mark up to four months old: 747,005 where 1,500
    Class B were worth 878,130 and A closed at 879,077."""
    out = []
    for i in ISSUERS.values():
        smallest = min(i.units, key=lambda s: i.units[s])
        out += [f"  SELECT '{s}', pdt, round(pclose * {u!r}, 4), 'iex_class', {rank!r} FROM (\n{closes}\n  )"
                f" WHERE symbol = '{smallest}'"
                for s, u in sorted(i.units.items()) if s != smallest]
    return "\n  UNION ALL\n".join(out)
