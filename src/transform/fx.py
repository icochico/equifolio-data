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


#: Currencies whose economies are hyperinflationary under IAS 29, and the first
#: period end from which that applies. Argentina: periods ending on or after
#: 1 July 2018. Turkey: periods ending on or after 30 June 2022.
HYPERINFLATIONARY: dict[str, date] = {
    "ARS": date(2018, 7, 1),
    "TRY": date(2022, 6, 30),
}


def _is_hyperinflationary(ccy: str, period_end: date) -> bool:
    since = HYPERINFLATIONARY.get(ccy)
    return since is not None and period_end >= since


class FxRates:
    """EUR-referenced daily rates, indexed for as-of and average lookups.

    Built once per run and handed to the normalizer, which stays free of I/O and
    fixture-testable.
    """

    def __init__(self, rows: list[tuple]) -> None:
        """`rows` is (quote, iso_date, rate) with base EUR, or
        (base, quote, iso_date, rate) where base is 'EUR' or 'USD'.

        The ECB publishes EUR-referenced rates; central banks outside its set
        (BCRA, BCRP, Banco de la Republica, NBK) quote their currency per US
        dollar. Both are kept, each in its own index, and a currency with a
        USD-quoted series is translated from that directly.
        """
        by_ccy: dict[str, list[tuple[date, float]]] = {}
        by_usd: dict[str, list[tuple[date, float]]] = {}
        for row in rows:
            base, quote, dt, rate = ("EUR", *row) if len(row) == 3 else row
            if not rate or rate <= 0:
                continue
            d = dt if isinstance(dt, date) else date.fromisoformat(str(dt)[:10])
            target = by_usd if str(base).upper() == "USD" else by_ccy
            target.setdefault(str(quote).upper(), []).append((d, float(rate)))
        self._dates, self._rates = self._index(by_ccy)
        self._usd_dates, self._usd_rates = self._index(by_usd)

    @staticmethod
    def _index(by_ccy):
        dates: dict[str, list[date]] = {}
        rates: dict[str, list[float]] = {}
        for ccy, pairs in by_ccy.items():
            pairs.sort()
            dates[ccy] = [p[0] for p in pairs]
            rates[ccy] = [p[1] for p in pairs]
        return dates, rates

    def currencies(self) -> set[str]:
        return set(self._dates) | set(self._usd_dates) | {"EUR"}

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

        # IAS 21.42: in a hyperinflationary economy EVERY amount, flows included,
        # translates at the closing rate. The filer has already restated its
        # figures to period-end purchasing power under IAS 29; averaging would
        # divide restated pesos by rates from months when a peso bought far more.
        if _is_hyperinflationary(ccy, end_d):
            start_d = None

        if ccy in self._usd_dates:
            # Quoted per US dollar by the issuing central bank.
            if start_d and start_d <= end_d:
                per_usd = self._window(self._usd_dates[ccy], self._usd_rates[ccy],
                                       start_d, end_d)
            else:
                per_usd = self._at(self._usd_dates[ccy], self._usd_rates[ccy], end_d)
            if not per_usd:
                return None
            rate = 1.0 / per_usd
            return value * rate, rate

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

    @staticmethod
    def _at(ds, rs, on):
        i = bisect.bisect_right(ds, on) - 1
        return rs[i] if i >= 0 else None

    @classmethod
    def _window(cls, ds, rs, start, end):
        lo, hi = bisect.bisect_left(ds, start), bisect.bisect_right(ds, end)
        if hi <= lo:
            return cls._at(ds, rs, end)
        w = rs[lo:hi]
        return sum(w) / len(w)


def load_from_clickhouse(client) -> FxRates:
    """Read the whole EUR-referenced series. ~220k rows, a few MB."""
    rows = client.query(
        "SELECT base, quote, toString(dt), rate FROM fx_rates FINAL "
        "WHERE base IN ('EUR', 'USD')"
    ).result_rows
    return FxRates([tuple(r) for r in rows])
