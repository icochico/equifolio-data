"""What a given API key is entitled to be served, by data licence.

The platform is itself a data vendor, so the question "may this customer legally
receive this row?" has to be answered by code rather than by remembering. Price
data is where it bites: US end-of-day prices at least one trading day old need no
exchange licence and no SIP entitlement — that part is free — but every *vendor*
attaches its own contract, and most free ones (Yahoo, Stooq, Tiingo's free tier)
forbid redistribution outright. Bars from those sources are perfectly fine
behind our own dashboard and must never reach a paying customer.

`ingest/eod.py` already records the licence status per provider; this module is
the serving-side half of that same fact, so there is one place to change when a
licence is signed. The rule is deliberately conservative: a source we cannot
prove is redistributable is withheld.

Entitlement rides on the plan, not the endpoint. An `internal` key — the one our
own dashboard uses — sees everything; `free` and `pro` are external customers
and see only redistributable sources.
"""
from __future__ import annotations

#: Datasets held under terms that forbid resale, and why. A dataset absent from
#: this map is redistributable — everything derived from SEC filings is public
#: domain, which is most of what the platform holds.
#:
#: Free is not the same as redistributable, and this is where that distinction
#: is recorded rather than remembered.
NON_REDISTRIBUTABLE: dict[str, dict[str, str]] = {
    # Withheld from API plans, but not unsellable: FINRA's terms allow it "in
    # conjunction with other fee-liable data … provided that there is no
    # additional or incremental fee charged for the Equity Data", with FINRA
    # named as the source and no onward redistribution by the end user. A
    # subscription that displays it qualifies; an API that hands customers the
    # rows to redistribute does not. `bundle` records the difference.
    "short_interest": {
        "license": "FINRA Equity Data terms",
        "reason": "FINRA forbids charging for the data itself and forbids end "
                  "users from redistributing it; it may only be displayed inside "
                  "a product, at no incremental fee, with FINRA named as source",
        "attribution": "Source: FINRA",
        "bundle": "Display inside a paid subscription at no incremental fee, "
                  "attributed to FINRA; never exported or resold as data",
    },
    "crypto_ohlcv": {
        "license": "Coinbase Market Data Terms",
        "reason": "Exchange market data licensed for personal or research use; "
                  "end-user applications need an authorised redistribution partner",
        "attribution": "Source: Coinbase",
    },
    # Derived data inherits its source's licence. These are computed from
    # `eod_bars` because 24 quarterly price marks cannot produce a 14-day RSI or
    # a 30-day realised volatility — and `eod_bars` is vendor-scraped, so the
    # arithmetic on top is no more redistributable than the prices under it.
    "price_analytics": {
        "license": "Vendor EOD terms (Yahoo Finance ToS)",
        "reason": "Computed from scraped end-of-day bars, which may be displayed "
                  "but not redistributed; a derived value carries its source's "
                  "licence",
        "attribution": "Derived from delayed vendor EOD data",
    },
    "investor_returns": {
        "license": "Vendor EOD terms (Yahoo Finance ToS)",
        "reason": "13F portfolios are public domain, but what they returned is computed "
                  "from scraped end-of-day bars, which may not be redistributed",
        "attribution": "Derived from SEC Form 13F and delayed vendor EOD data",
    },
    "official_disclosures": {
        "license": "Ethics in Government Act, 5 U.S.C. 13107(c)",
        "reason": "It is unlawful to use an official's financial disclosure for any "
                  "commercial purpose, other than by news media for dissemination to the "
                  "general public",
        "attribution": "Source: Clerk of the House of Representatives; US Office of Government Ethics",
    },
    "market_fear_greed": {
        "license": "Vendor EOD terms (Yahoo Finance ToS); Cboe delayed-quote terms",
        "reason": "Computed from scraped end-of-day bars and Cboe delayed quotes, "
                  "neither of which may be redistributed",
        "attribution": "Derived from delayed vendor EOD data and Cboe delayed quotes",
    },
    "news_prices": {
        "license": "Vendor EOD terms (Yahoo Finance ToS)",
        "reason": "Move sizes, rankings and fund comparisons are computed from "
                  "scraped end-of-day bars",
        "attribution": "Derived from delayed vendor EOD data",
    },
    "options_sentiment": {
        "license": "Cboe delayed-quote terms",
        "reason": "Put/call ratios and implied volatility aggregated from Cboe's "
                  "delayed feed — aggregation does not release vendor data for "
                  "redistribution",
        "attribution": "Derived from Cboe delayed quotes",
    },
}


#: The condition every customer accepts for model-derived data. TypeSafe's
#: Master Customer Agreement assigns us its output (§4.2) but forbids using it
#: "to perform model distillation, train a model to imitate the output of the
#: Services, or develop ... a similar or competing product" (§2.3(b)), and makes
#: us answer for our end users' acts as our own. So the condition travels with
#: the rows: stated in the response, in the inventory and in docs/api.md.
NO_MODEL_TRAINING = (
    "May not be used to train, fine-tune or distil a machine-learning model, or to build "
    "a product that classifies documents in competition with the classifier that "
    "produced it. Display, analysis, screening and redistribution inside your own "
    "product are permitted."
)

#: Datasets that may be resold, on a condition the customer accepts. Distinct
#: from NON_REDISTRIBUTABLE: these ARE sold. Keyed by table, which is also the
#: dataset name for each entry here.
USE_RESTRICTED: dict[str, dict[str, str]] = {
    # Jev's judgments about 8-K filings: event type, guidance and securities
    # flags, kind of security, price relevance. The headline in the same row
    # is the filing's own text, and the guidance figures the flags route to
    # are read from the filing by our parsers; neither is model output, but
    # they leave in the same rows, so the rows carry the condition.
    "eightk_classifications": {
        "license": "TypeSafe Master Customer Agreement (23 Sep 2026): output assigned to "
                   "Equifolio (§4.2), no distillation or competing models (§2.3(b))",
        "restriction": NO_MODEL_TRAINING,
    },
}


def use_restriction(dataset: str) -> str | None:
    """The condition on reselling `dataset`, or None if it has none."""
    return USE_RESTRICTED.get(dataset, {}).get("restriction")


def dataset_is_redistributable(dataset: str) -> bool:
    """Whether a dataset may be served to a paying customer."""
    return dataset not in NON_REDISTRIBUTABLE


def bundle_terms(dataset: str) -> str | None:
    """How a withheld dataset may still reach a paying customer, if at all.

    `None` means not at all. A string means the source permits it inside a
    product under those conditions — which is a decision for the product that
    displays it, not for this API, whose customers receive raw rows.
    """
    return NON_REDISTRIBUTABLE.get(dataset, {}).get("bundle")


def servable_dataset(plan, dataset: str) -> bool:
    """Whether this plan may receive `dataset` at all.

    Internal keys see everything; a customer key sees only what we may legally
    pass on. Refusing the whole dataset — rather than filtering rows as `/v1/eod`
    does — is right when the restriction is on the source itself and not on which
    provider a row came from.
    """
    return bool(getattr(plan, "internal", False)) or dataset_is_redistributable(dataset)


def dataset_refusal(dataset: str) -> str:
    """The message a refused dataset returns. Names the terms, not just 'no'."""
    meta = NON_REDISTRIBUTABLE.get(dataset, {})
    return (f"{dataset} is not available on this plan: "
            f"{meta.get('reason', 'the source forbids redistribution')} "
            f"({meta.get('license', 'source terms')})")


def attribution(dataset: str) -> str | None:
    """Attribution the source's terms require wherever the data is shown."""
    return NON_REDISTRIBUTABLE.get(dataset, {}).get("attribution")


def redistributable_sources() -> list[str]:
    """EOD `source` values a paying customer may legally be served.

    Read from the ingest provider registry so a newly-licensed feed becomes
    servable by registering it there, with no second list to keep in step.
    """
    from src.ingest.eod import redistributable_providers

    return redistributable_providers()


def servable_eod_sources(plan) -> list[str] | None:
    """Sources this plan may receive, or `None` for "no restriction".

    `None` rather than "every source" so the caller can skip the SQL filter
    entirely for internal keys — an unfiltered query is both faster and
    unambiguous about intent.
    """
    return None if getattr(plan, "internal", False) else redistributable_sources()


#: Metric categories computed from vendor end-of-day bars rather than filings:
#: returns, moving averages, 52-week range, volatility, RSI and volume
#: (`metrics/engine/price_executors.py`). A derived value carries its input's
#: licence, so these are withheld from customer keys whatever price feed the
#: valuation metrics use.
VENDOR_METRIC_CATEGORIES = {"market"}


def metric_is_servable(plan, metric: str) -> bool:
    """Whether `plan` may read `metric`."""
    from src.api import catalog

    if getattr(plan, "internal", False):
        return True
    meta = catalog.catalog().get(metric)
    return not (meta and meta["category"] in VENDOR_METRIC_CATEGORIES)


def price_data_is_redistributable() -> bool:
    """Whether price-derived metrics may be served to a customer.

    Metric rows carry no source column, so this asks the coarser question: which
    price relation did the compute engine read? `price_marks` is derived from
    13F filings and is public domain, so everything computed from it — market
    cap, P/E, EV/EBITDA and the rest of Tier 2 — may be resold. `eod_bars` holds
    vendor-scraped prices, and a derived value does not launder its input's
    licence, so that setting withholds the whole price-derived grid.

    Coarse on purpose: it reads the current configuration, not the provenance of
    each stored row, so flipping `METRIC_PRICE_SOURCE` changes the answer for
    rows computed under the old one. Erring toward withholding is the only safe
    direction for a licensing check, and the fix for the other direction is to
    recompute.
    """
    import os

    from src.ingest.eod import DERIVED_SOURCES, PROVIDERS

    source = os.environ.get("METRIC_PRICE_SOURCE", "price_marks")
    if source == "price_marks":
        return True  # 13F-derived; see transform/price_marks.py
    if source in DERIVED_SOURCES:
        return True
    provider = PROVIDERS.get(os.environ.get("EOD_PROVIDER", "tiingo"))
    return bool(provider and provider.redistributable)


def daily_grid_withheld(plan) -> bool:
    """Whether `plan` must not see the price-derived daily grid: a customer
    key while the configured price feed forbids redistribution. Asked of every
    metric reader, not only of an explicit `period=daily`: a series with no
    period, and the latest value rank, screen and compare take, include the
    daily grid too."""
    return not getattr(plan, "internal", False) and not price_data_is_redistributable()


def valuation_attribution(metrics) -> str | None:
    """IEX's credit when `metrics` include the valuation family.

    Market value and the multiples are struck on IEX's latest close
    (load/compute.py `_LATEST_IEX_CLOSE_SQL`), and IEX's terms ask for credit
    wherever its data is shown. Per metric, not per row: an older point on a
    13F mark carries the credit too, which overstates IEX's part but never
    omits it.
    """
    from src.api import catalog
    from src.ingest import iex_hist

    cat = catalog.catalog()
    if any((cat.get(m) or {}).get("category") == "valuation" for m in metrics):
        return iex_hist.ATTRIBUTION
    return None


def withheld_notice(plan, withheld: int) -> dict | None:
    """The `license` block on a response, or `None` when nothing was withheld.

    An empty `bars` list is otherwise indistinguishable from "we have no data
    for this symbol", which would be a lie about our coverage and would send a
    customer hunting for a bug on their side.
    """
    if withheld <= 0:
        return None
    return {
        "withheld_rows": withheld,
        "reason": "source not licensed for redistribution",
        "servable_sources": servable_eod_sources(plan) or [],
        "detail": "These bars come from a provider whose terms forbid "
                  "redistribution. They back internal use only.",
    }
