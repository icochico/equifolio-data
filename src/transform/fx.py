"""Translate foreign-currency filings into USD.

Foreign private issuers report in their own currency — Cameco in CAD, Shell in
USD but Novartis's peers in CHF, America Movil in MXN. 209 of the 358 IFRS
filers with a revenue tag do, and until now every one of them was skipped
outright, because the alternative was worse: recording 3.48bn CAD in a column
everything else reads as USD would have overstated Cameco by roughly 40% with
nothing on the page to say so.

Two rates, not one, and which one applies depends on what the number IS:

* **Flows** — revenue, net income, cash flow — accrue across a period, so they
  translate at the AVERAGE rate over it (IAS 21.22, ASC 830-30-45-3). A year's
  revenue earned while the currency slid 15% is not worth its year-end value.
* **Stocks** — assets, liabilities, equity — exist at one instant, so they
  translate at the CLOSING rate on the period end.

Mixing the two is not a rounding difference. For a year in which a currency
moved 15%, translating revenue at the closing rate misstates it by most of that.

ECB rates are EUR-referenced (1 EUR = `rate` units of the quote currency), so
every conversion goes through the euro: USD per CCY = (EUR->USD) / (EUR->CCY).
The euro leg cancels, and EUR itself is the degenerate case where the second
term is 1.
"""
from __future__ import annotations

import bisect
from datetime import date


class FxRates:
    """EUR-referenced daily rates, indexed for as-of and average lookups.

    Built once per run and handed to the normalizer, which stays free of I/O and
    fixture-testable.
    """

    def __init__(self, rows: list[tuple[str, str, float]]) -> None:
        """`rows` is (quote, iso_date, rate) with base EUR throughout."""
        by_ccy: dict[str, list[tuple[date, float]]] = {}
        for quote, dt, rate in rows:
            if not rate or rate <= 0:
                continue
            d = dt if isinstance(dt, date) else date.fromisoformat(str(dt)[:10])
            by_ccy.setdefault(quote.upper(), []).append((d, float(rate)))
        self._dates: dict[str, list[date]] = {}
        self._rates: dict[str, list[float]] = {}
        for ccy, pairs in by_ccy.items():
            pairs.sort()
            self._dates[ccy] = [p[0] for p in pairs]
            self._rates[ccy] = [p[1] for p in pairs]

    def currencies(self) -> set[str]:
        return set(self._dates) | {"EUR"}

    def _as_of(self, ccy: str, on: date) -> float | None:
        """The rate in force on `on`: the last published on or before it.

        Rates publish on business days, so a period ending on a weekend or a
        holiday has no row of its own and must carry the previous one forward
        rather than fail.
        """
        if ccy == "EUR":
            return 1.0
        ds = self._dates.get(ccy)
        if not ds:
            return None
        i = bisect.bisect_right(ds, on) - 1
        return self._rates[ccy][i] if i >= 0 else None

    def _average(self, ccy: str, start: date, end: date) -> float | None:
        """Mean of the rates published across [start, end].

        A window with no publications at all — too short, or before the series
        begins — falls back to the as-of rate rather than returning nothing: one
        defensible rate beats discarding the fact.
        """
        if ccy == "EUR":
            return 1.0
        ds = self._dates.get(ccy)
        if not ds:
            return None
        lo = bisect.bisect_left(ds, start)
        hi = bisect.bisect_right(ds, end)
        if hi <= lo:
            return self._as_of(ccy, end)
        window = self._rates[ccy][lo:hi]
        return sum(window) / len(window)

    def to_usd(self, value: float, ccy: str, end: str, start: str | None = None
               ) -> tuple[float, float] | None:
        """`value` in `ccy` as USD, with the rate used. None when uncoverable.

        `start` present marks a flow and selects the average rate; absent marks
        an instant and selects the closing rate.
        """
        ccy = (ccy or "").upper()
        if ccy == "USD":
            return value, 1.0
        try:
            end_d = date.fromisoformat(str(end)[:10])
            start_d = date.fromisoformat(str(start)[:10]) if start else None
        except (ValueError, TypeError):
            return None

        if start_d and start_d <= end_d:
            usd = self._average("USD", start_d, end_d)
            src = self._average(ccy, start_d, end_d)
        else:
            usd = self._as_of("USD", end_d)
            src = self._as_of(ccy, end_d)
        if not usd or not src:
            return None
        # EUR cancels: (USD per EUR) / (CCY per EUR) = USD per CCY.
        rate = usd / src
        return value * rate, rate


def load_from_clickhouse(client) -> FxRates:
    """Read the whole EUR-referenced series. ~220k rows, a few MB."""
    rows = client.query(
        "SELECT quote, toString(dt), rate FROM fx_rates FINAL WHERE base = 'EUR'"
    ).result_rows
    return FxRates([(r[0], r[1], r[2]) for r in rows])
