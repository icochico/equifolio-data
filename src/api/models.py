"""Typed response models for the v1 API. Adding these as `response_model=` gives a
precise OpenAPI schema (the contract an SDK / /docs consume) without changing the
handlers' behavior. Rows with dynamic metric-name keys (screen/compare) keep a
typed envelope with flexible row objects."""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CatalogItem(BaseModel):
    id: str
    name: str
    category: str
    unit: str
    tier: int | None = None


class CatalogResponse(BaseModel):
    count: int
    metrics: list[CatalogItem]


class RankResult(BaseModel):
    rank: int
    symbol: str
    value: float | None = None


class RankResponse(BaseModel):
    metric: str
    order: str
    limit: int
    offset: int
    results: list[RankResult]
    #: IEX's credit when a valuation metric is included (`licensing.valuation_attribution`).
    attribution: str | None = None


class _Row(BaseModel):
    # screen/compare rows carry `symbol` plus one field per requested metric
    model_config = ConfigDict(extra="allow")
    symbol: str


class ScreenResponse(BaseModel):
    filters: list[str]
    limit: int
    offset: int
    count: int
    results: list[_Row]
    #: IEX's credit when a valuation metric is included (`licensing.valuation_attribution`).
    attribution: str | None = None


class LatestAsOf(BaseModel):
    #: the date the value describes (a period end, or the day for a daily metric)
    dt: str
    #: the grid it was read on: ttm, annual, quarterly, daily or snapshot
    period_type: str


class CompareResponse(BaseModel):
    symbols: list[str]
    metrics: list[str]
    data: list[_Row]
    #: {symbol: {metric: as-of}} for every non-null cell
    as_of: dict[str, dict[str, LatestAsOf]] = {}
    #: IEX's credit when a valuation metric is included (`licensing.valuation_attribution`).
    attribution: str | None = None


class MetricPoint(BaseModel):
    dt: str
    value: float | None = None
    #: which grid the point was computed on (quarterly/annual/ttm/daily/snapshot)
    period_type: str | None = None


class MetricSeriesResponse(BaseModel):
    symbol: str
    metric: str
    points: list[MetricPoint]
    #: IEX's credit when a valuation metric is included (`licensing.valuation_attribution`).
    attribution: str | None = None


class StatementRow(BaseModel):
    period_end: str
    field: str
    value: float | None = None
    #: The date the figure was first filed: when it became public.
    filed: str | None = None


class StatementsResponse(BaseModel):
    symbol: str
    statement: str
    period: str
    rows: list[StatementRow]


class RatiosResponse(BaseModel):
    """Ratios computed from the filed statements at request time (see
    `api/fin_ratios.py`). Each period is a free-form mapping of ratio name to
    value: percentages for margins, growth, returns and shares of revenue,
    multiples for coverage, liquidity and leverage; None where an input is
    not filed."""

    symbol: str
    period: str
    #: The latest period end any statement reaches, and its first filing date.
    latest_period: str | None = None
    periods: list[dict]
    #: The latest trailing twelve months (quarterly requests only).
    ttm: dict | None = None
    #: Market value and multiples at the latest close the key may receive.
    valuation: dict | None = None


class EarningsQuarter(BaseModel):
    """One fiscal quarter as the company filed it."""

    period_end: str
    #: Diluted and basic EPS exactly as reported — GAAP/IFRS, never an adjusted
    #: figure. A vendor's "actual" is usually adjusted and will differ.
    eps_diluted: float | None = None
    eps_basic: float | None = None
    net_income: float | None = None
    revenue: float | None = None
    #: The day this quarter first reached the public, as an SEC filing date.
    filed: str | None = None
    #: Shares now per share then: 5 where a 5-for-1 split has happened since
    #: this quarter was filed. The EPS above is already divided by it, so the
    #: whole series is on today's basis; 1 where nothing has changed.
    split_factor: float = 1.0
    #: What was expected of the quarter before it was reported. NOT an analyst
    #: consensus — that is a vendor's property and appears in no filing. Either
    #: the company's own published guidance or, failing that, a forecast we
    #: computed from its filed history. `expected_source` says which.
    expected_eps: float | None = None
    #: "guidance" (the company's own, from its earnings release) or "model"
    #: (ours, from filed history). Absent when neither could be produced.
    expected_source: str | None = None
    #: For guidance, the basis the company stated it on: "gaap" or "non-gaap".
    expected_basis: str | None = None
    #: EPS as the company reported it on an ADJUSTED (non-GAAP) basis, from its
    #: own earnings release — the figure the market quotes and a consensus is
    #: struck against. Served only where the release's GAAP figure reconciles
    #: with the XBRL one, which proves the release was read correctly.
    eps_adjusted: float | None = None


class EarningsResponse(BaseModel):
    symbol: str
    quarters: list[EarningsQuarter]


class Holder(BaseModel):
    name: str
    cik: int | None = None
    shares: float | None = None
    value: float | None = None
    #: The position as a percentage of the filer's reported holdings.
    portfolio_pct: float | None = None
    #: Shares a quarter earlier, on this quarter's share basis: 0 for a new
    #: position, null where the filer did not report that quarter.
    shares_prior: float | None = None


class HoldersResponse(BaseModel):
    symbol: str
    period: str | None = None
    prior_period: str | None = None
    #: Every filer holding the stock in `period`, of which `holders` are the largest.
    filers: int = 0
    holders: list[Holder]


class HolderChange(BaseModel):
    name: str
    cik: int | None = None
    shares: float
    shares_prior: float
    change: float
    new_position: bool
    exited: bool


class HolderChangesResponse(BaseModel):
    symbol: str
    period: str | None = None
    prior_period: str | None = None
    source: str
    buyers: list[HolderChange]
    sellers: list[HolderChange]


class FlowBenchmarkResponse(BaseModel):
    index: str
    period: str | None = None
    members_as_of: str | None = None
    companies: int
    median_pct: float | None = None
    p25_pct: float | None = None
    p75_pct: float | None = None
    source: str
    membership_source: str


class MarketSnapshotItem(BaseModel):
    symbol: str
    as_of: str | None = None
    price: float | None = None
    price_date: str | None = None
    #: "iex" | "ftd" | "iex_class" (another class's, converted) | "13f_mark" | "nport_nav" | "" (no price)
    price_source: str = ""
    market_cap: float | None = None
    enterprise_value: float | None = None
    pe: float | None = None
    ps: float | None = None
    pfcf: float | None = None
    ev_ebitda: float | None = None
    ev_revenue: float | None = None
    price_to_book: float | None = None
    volatility_1y: float | None = None
    forward_revenue_growth: float | None = None
    #: "guidance" | "forecast" | ""
    forward_revenue_source: str = ""
    #: An overnight move by about a split ratio after the last filed share
    #: count (a split or a separation): market value and multiples are
    #: withheld until a filing settles the count. 1 if none.
    split_factor: float = 1.0
    #: The book lens (transform/book_lens.py): tangible book per common share
    #: (traded basis), ROTE and its basis, the cohort ("bank" | "life" | "pc"
    #: | ""), the fitted P/TB and the cohort's residual spread that day.
    tbvps_common: float | None = None
    rote: float | None = None
    rote_basis: str = ""
    book_lens_cohort: str = ""
    justified_ptb: float | None = None
    book_lens_resid_sd: float | None = None


class MarketSnapshotResponse(BaseModel):
    items: list[MarketSnapshotItem]
    #: IEX's required credit, present whenever an item is priced from IEX.
    attribution: str | None = None
    license: str | None = None


class EodBar(BaseModel):
    dt: str
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    volume: float | None = None
    adj_close: float | None = None
    #: The feed the bar came from ('yahoo', 'iex', ...).
    source: str | None = None


class LicenseNotice(BaseModel):
    """Why some rows are absent. Present only when the licence withheld data."""

    withheld_rows: int
    reason: str
    servable_sources: list[str] = []
    detail: str = ""


class EodResponse(BaseModel):
    symbol: str
    bars: list[EodBar]
    #: Set when the caller's licence excluded rows we hold. Absent otherwise.
    license: LicenseNotice | None = None
    #: Credit a source's terms require wherever its bars are shown (IEX's).
    attribution: str | None = None
    attribution_url: str | None = None


class ShortInterestPoint(BaseModel):
    settlement_date: str
    short_interest: int | None = None
    avg_daily_volume: int | None = None
    days_to_cover: float | None = None


class ShortInterestResponse(BaseModel):
    symbol: str
    points: list[ShortInterestPoint]
    #: FINRA's terms require it be named wherever this data is shown.
    attribution: str = "Source: FINRA"


class PriceMark(BaseModel):
    dt: str
    close: float | None = None
    #: how many 13F filers the median was taken over
    filers: int | None = None
    source: str = ""


class RatingFactor(BaseModel):
    key: str
    label: str = ""
    unit: str = ""
    value: float | None = None
    #: sector percentile (0..1) where the input is ranked within its sector
    pct: float | None = None
    period_end: str | None = None
    #: signed, in model units: positive helps the rating
    impact: float = 0.0
    #: missing for this company and filled at its sector's median
    imputed: bool = False


class Rating(BaseModel):
    as_of: str
    score: float | None = None
    prediction: float | None = None
    model_version: int = 0
    not_rated_reason: str = ""
    factors: list[RatingFactor] = []


class RatingsResponse(BaseModel):
    symbol: str
    ratings: dict[str, Rating]
    #: the credit the price sources ask for (IEX's terms require it)
    attribution: str = ""


class ProFormaGrowth(BaseModel):
    growth: float
    current: float
    prior: float
    accession: str
    filed: str


class StatedOrganic(BaseModel):
    #: a fraction; value_pct is the figure as printed, in percent
    growth: float
    value_pct: float
    period_end: str
    period_type: str
    words: str
    accession: str
    filed: str
    url: str = ""


class GrowthBreakdownResponse(BaseModel):
    symbol: str
    fy_end: str | None = None
    prior_fy_end: str | None = None
    revenue: float | None = None
    prior_revenue: float | None = None
    #: fractions
    reported_growth: float | None = None
    acquisitions: float | None = None
    acquisition_intensity: float | None = None
    pro_forma: ProFormaGrowth | None = None
    stated_organic: StatedOrganic | None = None


class PriceMarksResponse(BaseModel):
    symbol: str
    marks: list[PriceMark]
    #: These are as-traded quarter-end prices, never split-adjusted.
    adjusted: bool = False


class EtfHolding(BaseModel):
    ticker: str = ""
    issuer: str = ""
    cusip: str = ""
    shares: float | None = None
    value: float | None = None
    #: percent of the fund's net assets
    pct: float | None = None
    #: N-PORT asset category: EC common, EP preferred, OTHER (a private
    #: portfolio company or vehicle).
    asset_cat: str = ""
    #: The security itself: "Databricks, Inc. (Series L Preferred Stock)".
    title: str = ""
    #: The company the position is in: the issuer without its class wording,
    #: or the company behind a holding vehicle.
    company: str = ""
    #: `company` normalised, for grouping a company's several securities.
    company_key: str = ""
    #: Privately held: restricted, valued at fair-value level 3, or with no CUSIP.
    private: bool = False
    #: Held through a vehicle (SPV, co-investment vehicle) rather than directly.
    via_vehicle: bool = False
    #: A vehicle no filing yet says the company of: `company` is its own name.
    undisclosed: bool = False
    fair_value_level: str = ""
    country: str = ""
    #: The same security at the fund's previous filing, when it held it then:
    #: value over balance, against today's, is the fund's re-mark per share.
    prev_value: float | None = None
    prev_shares: float | None = None
    prev_period: str | None = None
    #: Whether the fund held this company at its previous filing, through any
    #: security or vehicle. None when the fund has no earlier filing on record.
    held_before: bool | None = None


class FundNav(BaseModel):
    """What one share of a closed-end fund holds."""
    per_share: float
    as_of: str
    #: "reported" by the fund, or "estimated" from a later N-PORT's net assets
    #: over the share count implied at the reported date.
    method: str
    source: str = ""
    #: The figure the estimate starts from, when `method` is "estimated".
    reported_per_share: float | None = None
    reported_as_of: str | None = None


class EtfHoldingsResponse(BaseModel):
    symbol: str
    fund_name: str = ""
    period_end: str = ""
    holdings: list[EtfHolding]
    #: Percent of net assets in money-market funds: the fund's cash.
    cash_pct: float | None = None
    #: Net assets at `period_end`, as filed.
    net_assets: float | None = None
    #: NAV per share, for a fund that reports one (closed-end funds).
    nav: FundNav | None = None


class EtfExposure(BaseModel):
    fund_ticker: str = ""
    fund_name: str = ""
    shares: float | None = None
    value: float | None = None
    pct: float | None = None
    period_end: str = ""
    #: ETF | Fund (a mutual-fund share class)
    fund_type: str = ""
    #: The stock's place in the fund's portfolio, 1 = its largest position.
    rank: int | None = None
    holdings_count: int | None = None
    #: The fund's net assets at the same period, from its N-PORT.
    net_assets: float | None = None


class EtfExposureResponse(BaseModel):
    symbol: str
    funds: list[EtfExposure]


class SymbolListing(BaseModel):
    symbol: str
    name: str = ""
    exchange: str = ""
    #: Stock | ETF | Fund
    asset_type: str = ""


class SymbolsResponse(BaseModel):
    count: int
    symbols: list[SymbolListing]


class InsiderTransaction(BaseModel):
    txn_date: str
    insider_name: str = ""
    insider_role: str = ""
    #: Section 16 transaction code — P purchase, S sale, A grant, M option
    #: exercise, F tax withholding, G gift.
    code: str = ""
    shares: float | None = None
    #: Absent where the filing reports no price (a gift has none) or where the
    #: reported price was not a share price.
    price: float | None = None
    value: float | None = None
    filed: str = ""
    #: D when the shares are held directly, I through a spouse, trust or entity;
    #: blank for rows loaded before the filing's ownership was kept.
    ownership: str = ""


class InsiderTransactionsResponse(BaseModel):
    symbol: str
    transactions: list[InsiderTransaction]


class InsiderMonth(BaseModel):
    #: First day of the month bucket.
    month: str
    bought_value: float = 0.0
    sold_value: float = 0.0
    bought_shares: float = 0.0
    sold_shares: float = 0.0
    #: Distinct insiders, not filings — one officer selling in eight tranches
    #: is one seller.
    buyers: int = 0
    sellers: int = 0
    filings: int = 0


class InsiderActivityResponse(BaseModel):
    symbol: str
    months: list[InsiderMonth]


class OptionPosition(BaseModel):
    holder_name: str = ""
    holder_cik: int = 0
    #: 'Put' or 'Call', as filed.
    put_call: str = ""
    #: Underlying shares as filed. Units are not consistent across filers —
    #: rank and compare on `value`, not this.
    shares: float | None = None
    value: float | None = None
    period_end: str = ""


class OptionPositionsResponse(BaseModel):
    symbol: str
    positions: list[OptionPosition]


class FailPoint(BaseModel):
    settlement_date: str
    #: Shares that failed to deliver in NSCC's CNS system. Not short interest.
    quantity: int = 0
    #: The SEC's own closing price for that settlement date. Public domain.
    price: float | None = None


class PublicClose(BaseModel):
    dt: str
    close: float


class PublicClosesResponse(BaseModel):
    symbol: str
    interval: str
    closes: list[PublicClose]
    #: As traded; the SEC does not adjust for later splits.
    adjusted: bool = False
    source: str = "SEC fails-to-deliver data (public domain)"
    redistributable: bool = True


class FailsToDeliverResponse(BaseModel):
    symbol: str
    points: list[FailPoint]


class Peer(BaseModel):
    symbol: str
    name: str = ""
    sic: str = ""
    industry: str = ""
    sector: str = ""
    market_cap: float | None = None
    #: True when the peer shares the exact SIC code rather than only the sector.
    same_industry: bool = False
    #: Why it is a peer: "business" (its filed description reads like the
    #: subject's), "industry" (same SIC group) or "sector" (size filler).
    basis: str = ""
    #: Description similarity, 0-1, for business matches.
    similarity: float | None = None


class PeersResponse(BaseModel):
    symbol: str
    sic: str = ""
    industry: str = ""
    peers: list[Peer]
    #: IEX's credit when a valuation metric is included (`licensing.valuation_attribution`).
    attribution: str | None = None


class MaterialEvent(BaseModel):
    filed: str
    #: The date of the event itself, which can precede the filing.
    period: str = ""
    accepted_at: str = ""
    #: The triggering items in the SEC's own wording, joined with " · ".
    items: str = ""
    url: str = ""
    accession: str = ""


class EventsResponse(BaseModel):
    symbol: str
    events: list[MaterialEvent]


class EarningsDate(BaseModel):
    symbol: str
    name: str = ""
    #: The release date: as filed when reported, as projected otherwise.
    date: str
    #: "bmo" before the open, "dmh" during market hours, "amc" after the close
    #: (US Eastern), from EDGAR's acceptance stamp.
    session: str = ""
    #: "reported" (filed with the SEC) or "projected" (an estimate).
    status: str
    period_end: str
    fiscal_period: str = ""
    #: For a projection: the release a year earlier it is carried forward from.
    basis_released: str = ""
    #: Filing-based market cap (shares outstanding × SEC-derived price).
    market_cap: float | None = None


class EarningsCalendarResponse(BaseModel):
    start: str
    end: str
    source: str
    dates: list[EarningsDate]


class EarningsRelease(BaseModel):
    period_end: str
    fiscal_period: str
    released_at: str
    session: str
    form: str
    accession: str
    #: True while the results are out but the 10-Q/10-K is not yet filed; the
    #: period end is then inferred from the company's fiscal calendar.
    inferred_period: bool = False


class EarningsProjection(BaseModel):
    period_end: str
    fiscal_period: str
    expected_date: str
    session: str
    method: str
    basis_period_end: str
    basis_released: str


class EarningsDatesResponse(BaseModel):
    symbol: str
    next: list[EarningsProjection]
    history: list[EarningsRelease]


class ReactionAverage(BaseModel):
    mean: float
    n: int
    up: int
    spy: float | None = None


class EarningsReaction(BaseModel):
    """One release and the moves after it, as fractions; null where not yet
    reached, not priced, or past a split no filing records yet (`note`)."""
    period_end: str
    fiscal_period: str
    release_date: str
    session: str
    form: str
    base_date: str | None
    base_close: float | None
    moves: dict[str, float | None]
    spy: dict[str, float | None]
    split_factor: float
    note: str | None = None


class NextReport(BaseModel):
    expected_date: str
    session: str


class EarningsReactionsResponse(BaseModel):
    symbol: str
    as_of: str | None
    horizons: list[int]
    releases: list[EarningsReaction]
    average: dict[str, ReactionAverage | None]
    next: NextReport | None = None
    attribution: str
    attribution_url: str


class RiskProfileRow(BaseModel):
    symbol: str
    return_1m: float | None
    return_3m: float | None
    return_6m: float | None
    volatility_6m: float | None
    beta_6m: float | None
    max_drawdown_6m: float | None
    #: only when the request named `against`
    corr_6m: float | None = None
    as_of: str | None
    bars: int


class RiskProfileResponse(BaseModel):
    rows: list[RiskProfileRow]
    benchmark: str
    attribution: str
    attribution_url: str


class GuidanceFigure(BaseModel):
    """One guided figure as a company filed it in an earnings release."""

    #: revenue | revenue_growth | adjusted_ebitda | free_cash_flow | gross_margin (pct)
    metric: str
    basis: str = ""
    scope: str                      # 'quarter' | 'year'
    fiscal_year: int
    fiscal_quarter: int = 0
    period_end: str
    unit: str                       # 'usd' | 'pct'
    low: float
    high: float
    mid: float
    #: The range the release says this one replaces, when it says so.
    prior_low: float | None = None
    prior_high: float | None = None
    #: Change of the midpoint against the previous filing that guided the same
    #: period (or the stated prior range): a fraction for amounts, percentage
    #: points for growth rates. None for a first statement.
    revision: float | None = None
    #: Filed revenue for the same period a year earlier, and the growth the
    #: guided midpoint implies against it, in percent. Revenue only.
    year_ago: float | None = None
    implied_growth: float | None = None
    filed: str
    accession: str
    url: str = ""
    evidence: str = ""


class GuidanceResponse(BaseModel):
    symbol: str
    source: str
    #: The newest statement for each period not yet reported.
    current: list[GuidanceFigure]
    #: Every statement, newest filing first: the revision history.
    history: list[GuidanceFigure]


class Deal(BaseModel):
    """An acquisition or disposal as the company's 8-K reported it."""

    accession: str
    filed: str
    item: str                       # "1.01" | "2.01" | "3.02"
    status: str                     # "announced" | "completed"
    role: str                       # "acquirer" | "target" | "seller"
    counterparty: str = ""
    agreement: str = ""
    consideration: float | None = None
    consideration_basis: str = ""
    cash: float | None = None
    contingent: float | None = None
    shares_issued: float | None = None
    per_share: float | None = None
    form: str = ""                  # "cash" | "stock" | "mixed" | ""
    #: Announced and not yet reported complete.
    pending: bool = False
    #: Completed after the latest filed balance sheet, so the statements do not
    #: include it yet.
    unreflected: bool = False
    #: Completed before that balance sheet was FILED: its cover-page share
    #: count, taken weeks after the period ended, already includes any shares
    #: issued in the deal.
    in_share_count: bool = False
    evidence: str = ""
    url: str = ""


class DealsResponse(BaseModel):
    symbol: str
    source: str
    #: The period end of the latest balance sheet the deals are set against.
    balance_sheet_as_of: str | None = None
    balance_sheet_filed: str | None = None
    deals: list[Deal]


class SentimentPoint(BaseModel):
    """One day of per-stock sentiment inputs.

    Every field is optional and independently so. The two families have
    different histories — price measures are recomputable years back from
    `eod_bars`, options measures exist only from the day capture began — and a
    missing value means "not measured", never "neutral". Rendering a null as a
    midpoint would invent calm that was never observed.
    """
    dt: str
    # Price-derived: recomputable for any past date.
    rsi_14: float | None = None
    volatility_30d: float | None = None
    volatility_1y: float | None = None
    pct_off_52w_high: float | None = None
    pct_above_52w_low: float | None = None
    price_vs_sma_50: float | None = None
    price_vs_sma_200: float | None = None
    momentum_12_1: float | None = None
    return_1m: float | None = None
    return_3m: float | None = None
    avg_dollar_volume_30d: float | None = None
    # Options-derived: forward-accumulating only, no history before capture.
    put_call_volume: float | None = None
    put_call_oi: float | None = None
    iv_atm_put: float | None = None
    iv_atm_call: float | None = None
    iv_skew: float | None = None


class FearGreedComponent(BaseModel):
    key: str
    label: str
    family: str
    #: The raw measurement in its own units, so a reader can check the score.
    raw: float
    #: 0-100: 0 extreme fear, 100 extreme greed.
    score: float
    #: Past observations the percentile was taken against.
    observations: int
    #: What the signal measures, in a sentence (market index only).
    explanation: str | None = None


class FearGreedPoint(BaseModel):
    dt: str
    score: float
    label: str


class FearGreedResponse(BaseModel):
    symbol: str
    #: None when nothing could be scored — distinct from a neutral 50.
    score: float | None
    label: str
    components: list[FearGreedComponent]
    #: Components that reported nothing, named. An absent input should be
    #: visible rather than quietly shrinking the average.
    missing: list[str]
    #: Share of components that reported, 0-100. Seven of seven is a reading;
    #: two of seven is an indication.
    confidence: float
    #: Point-in-time history: each score uses only what was known that day.
    history: list[FearGreedPoint]
    #: Always false — every input derives from vendor EOD bars or Cboe delayed
    #: quotes.
    redistributable: bool = False


class MarketFearGreedResponse(BaseModel):
    #: The session the reading is for: today when live levels were applied.
    dt: str | None
    #: None when nothing could be scored, distinct from a neutral 50.
    score: float | None
    label: str
    #: Share of the six signals that reported, 0-100.
    confidence: float
    components: list[FearGreedComponent]
    missing: list[str]
    #: Stored daily readings, oldest first; never includes a live reading.
    history: list[FearGreedPoint]
    #: True when live index levels stood in for today's close.
    live: bool = False
    #: Limits of the reading a user should know about.
    notes: list[str]
    redistributable: bool = False
    use_restriction: str | None = None


class SentimentResponse(BaseModel):
    symbol: str
    points: list[SentimentPoint]
    #: Which component families actually returned data, so a caller can say
    #: "options history starts here" instead of drawing a line from zero.
    coverage: dict[str, int]


class LineageSource(BaseModel):
    fact: str
    value: float | None = None
    period_end: str
    filed: str
    source_tag: str | None = None
    filing_url: str | None = None


class ExplainResponse(BaseModel):
    symbol: str
    metric: str
    name: str
    value: float | None = None
    as_of: str | None = None
    period_type: str | None = None
    window: str | None = None
    unit: str | None = None
    tier: int | None = None
    definition: str | None = None
    formula: str | None = None
    inputs: list[str]
    sources: list[LineageSource]
    as_reported_filed: str | None = None
    #: IEX's credit when a valuation metric is included (`licensing.valuation_attribution`).
    attribution: str | None = None


class ChartGuidance(BaseModel):
    metric: str
    scope: str
    period_end: str
    unit: str
    low: float
    high: float
    prior_low: float | None = None
    prior_high: float | None = None


class ChartEvent(BaseModel):
    #: The day it was filed (earnings: the release's acceptance date).
    date: str
    #: earnings | guidance | dilution
    kind: str
    title: str
    detail: str = ""
    url: str = ""
    accession: str = ""
    #: The outlook stated in this filing, when it stated one.
    guidance: list[ChartGuidance] = []


class ChartEventsResponse(BaseModel):
    symbol: str
    since: str
    events: list[ChartEvent]
    #: Set when the rows include model-derived ones (dilution), as on
    #: /discover/dilution.
    use_restriction: str | None = None


class UsageResponse(BaseModel):
    plan: str
    daily_requests: int
    used_today: int
    remaining: int
    history_years: int | None = None


class NewestFilingResponse(BaseModel):
    """What the company has filed since a day; all null when nothing."""

    symbol: str
    form: str | None = None
    filed: str | None = None
    url: str | None = None


class ResearchYear(BaseModel):
    year: int
    categories: int
    known_categories: list[str] = []


class ResearchResponse(BaseModel):
    """Analyst "Leader" placements per year for one company."""

    symbol: str
    years: list[ResearchYear] = []
    latest_year: int | None = None
    latest_categories: int = 0
    change_vs_prior: int | None = None
    first_year: int | None = None
    firms: list[str] = []


class ProfileResponse(BaseModel):
    """Company profile from SEC submissions (sector/industry without a vendor)."""

    symbol: str
    cik: int | None = None
    name: str = ""
    #: The SIC as the company files it with the SEC.
    sic: str = ""
    #: The SIC to classify by: `sic`, except for a filer on the non-lender list
    #: (a bitcoin miner or crypto exchange filing under 6199 "Finance Services"),
    #: which reads a non-financial code. Sector and industry follow it.
    effective_sic: str = ""
    industry: str = ""
    sector: str = "Unknown"
    exchange: str = ""
    fiscal_year_end: str = ""
    #: Business address as the registrant files it.
    hq_city: str = ""
    hq_state: str = ""
    hq_street: str = ""
    hq_zip: str = ""
    phone: str = ""
    state_of_incorporation: str = ""
    entity_type: str = ""
    #: Read off the officer titles on the company's own Form 4 filings.
    ceo: str = ""
    ceo_title: str = ""
    #: Item 1 of the latest 10-K, and the headcount from its human-capital
    #: disclosure. Both are prose in the filing, so both can be absent.
    description: str = ""
    employees: int | None = None
    #: Share of employees who left in the year, where the 10-K states it.
    employee_turnover: float | None = None
    #: The 10-K the two above were read from.
    description_source: str = ""
    #: Ordinary shares per traded share. Share counts and EPS here are per
    #: ordinary share, so a per-share figure set against an ADS price must be
    #: scaled by it (TSMC 5, Banco de Chile 200). 1 when the symbol is not an ADS.
    adr_ratio: float = 1.0
    #: The 20-F / 40-F it was read from; empty when no ratio is on record.
    adr_ratio_source: str = ""


class TtmFigure(BaseModel):
    """One figure: its value, the period it runs to, and how it was formed
    (quarters, rollforward or annual for flows; absent for balances)."""

    value: float
    period_end: str
    basis: str | None = None


class Listing(BaseModel):
    ipo_date: str
    accession: str
    #: The prospectus supplied at least one figure in this item.
    from_prospectus: bool = False


class FundamentalsItem(BaseModel):
    symbol: str
    flows: dict[str, TtmFigure] = {}
    #: The same flows a year earlier, for growth.
    prior_flows: dict[str, TtmFigure] = {}
    balance: dict[str, TtmFigure] = {}
    shares: dict[str, TtmFigure] = {}
    latest_filed: str | None = None
    #: Set for a company that listed by IPO less than a year ago: when, and the
    #: prospectus whose statements fill the trailing year its XBRL cannot form.
    listing: Listing | None = None


class SegmentPeer(BaseModel):
    symbol: str
    similarity: float
    #: named: the company names it as a competitor; business: the description.
    basis: str


class Segment(BaseModel):
    name: str
    period_end: str
    #: Length of the period the figures cover: 3, 6, 9 or 12 months.
    months: int
    revenue: float
    #: Of the segments' revenue in that period.
    revenue_share: float | None = None
    #: Against the same months a year earlier.
    revenue_growth: float | None = None
    operating_margin: float | None = None
    gross_margin: float | None = None
    peers: list[SegmentPeer] = []


class SegmentsItem(BaseModel):
    symbol: str
    ipo_date: str
    segments: list[Segment]


class SegmentsResponse(BaseModel):
    """A new listing's reportable segments and each one's peers."""

    items: list[SegmentsItem]


class CustomerTextResponse(BaseModel):
    symbol: str
    text: str
    accession: str
    filed: date | None = None


class OfficerPhoto(BaseModel):
    url: str
    page: str
    credit: str
    license: str


class Officer(BaseModel):
    name: str
    title: str
    #: ceo, chair, cfo, coo, legal, accounting, or none of them.
    office: str | None = None
    #: Open-market sales and purchases over a year, in dollars.
    sold: float
    bought: float
    last_filed: date
    photo: OfficerPhoto | None = None


class LeadershipFiling(BaseModel):
    filed: date
    url: str
    #: The news item its summary is written under.
    item: str | None = None
    summary: str | None = None


class ForecastRow(BaseModel):
    period_end: date
    fiscal_year: int
    fiscal_quarter: int | None = None
    low: float
    high: float
    actual: float


class Forecasts(BaseModel):
    scope: str
    rows: list[ForecastRow]


class CashReturned(BaseModel):
    period_end: date
    free_cash_flow: float
    buybacks: float
    dividends: float


class ManagementResponse(BaseModel):
    symbol: str
    officers: list[Officer]
    #: All insiders, directors among them, over a year.
    insiders_sold: float
    insiders_bought: float
    filings: list[LeadershipFiling]
    forecasts: Forecasts | None = None
    cash: CashReturned | None = None
    #: A year's change in the share count, in percent.
    share_count_growth: float | None = None
    employees: int | None = None
    turnover: float | None = None


class RevenuePart(BaseModel):
    name: str
    #: The filing's own tag for it, stable between reports.
    member: str
    revenue: float
    share: float
    #: Against the same period a year earlier, as the same filing states it.
    growth: float | None = None


class RevenueSplit(BaseModel):
    items: list[RevenuePart]
    #: Revenue the parts leave out: below zero for sales between segments.
    other: float


class RevenueCustomer(BaseModel):
    name: str
    #: Of the period's revenue.
    share: float


class RevenuePeriod(BaseModel):
    period_end: date
    #: 3, 6, 9 or 12.
    months: int
    revenue: float
    currency: str
    growth: float | None = None
    #: segment, product and geography, those whose parts add up to revenue.
    splits: dict[str, RevenueSplit]
    #: Which of segment and product says more about the business.
    business: str | None = None
    #: Single customers above the 10% a company must disclose. One tag may stand
    #: for several customers of the same size, so read their sum as "at least".
    customers: list[RevenueCustomer]
    accession: str
    form: str
    filed: date


class PolicyMeasure(BaseModel):
    """A law, rule or presidential action and what it means for one company."""

    id: str
    source: str
    title: str
    url: str
    published: date
    #: passed_both | presented | enacted | proposed_rule | final_rule
    stage: str
    stage_date: date
    effective_date: date | None = None
    #: The day it took or takes effect, else the day it reached its stage.
    since: date
    in_force: bool
    #: in_force | pending: `revenue_at_risk` counts. in_figures | helps |
    #: mixed | cost | unsized | no_effect: it is 0.
    status: str
    mechanism: str
    direction: str
    novelty: str
    summary: str
    quote: str
    country: str
    #: Share of the company's revenue filed for that country.
    share: float
    band: str
    stated_pct: float | None = None
    #: Share of total revenue, 0..1.
    revenue_at_risk: float
    #: filed (the company states the size) | judged (a reading of its words) | ""
    sized: str
    company_quote: str
    reason: str
    filing: str
    filing_url: str
    period_end: date
    assessed_at: datetime


class CountryRisk(BaseModel):
    """Caldara and Iacoviello (2022), geopolitical risk by country."""

    country: str
    share: float
    #: The latest month's place in the last twenty years, 0..1.
    percentile: float
    month: date


class PolicyResponse(BaseModel):
    symbol: str
    measures: list[PolicyMeasure] = []
    country_risk: list[CountryRisk] = []


class AiRefreshResponse(BaseModel):
    """What `POST /v1/ai/refresh/{symbol}` read, step by step."""

    symbol: str
    #: Things newly read or rewritten, by step.
    steps: dict[str, int] = {}
    failed: list[str] = []
    #: Claude's, at list price; Jev's fraction of a cent is left out.
    cost_usd: float = 0.0


class AuditFact(BaseModel):
    """The statement figure an item is, as `financials_std` keys it."""

    field: str
    period_end: str
    period_type: str
    #: Shown as an amount whichever sign it was filed with (an outflow).
    unsigned: bool = False


class AuditHolder(BaseModel):
    """The 13F filer an item names, and the two quarters it compares."""

    cik: int
    period: str
    prior: str


class AuditItem(BaseModel):
    """One thing the app shows about a company."""

    id: str
    tab: str
    label: str
    value: float | str
    unit: str = "text"
    period: str = ""
    fact: AuditFact | None = None
    holder: AuditHolder | None = None
    #: The filing's words the app shows beside a text.
    quote: str = ""
    #: Whether Claude reads the filings for it.
    read: bool = False


class AiAuditRequest(BaseModel):
    items: list[AuditItem] = Field(max_length=20_000)


class AuditVerdict(BaseModel):
    id: str
    #: confirmed, wrong, doubtful, not_found or unchecked.
    verdict: str
    #: The right value, for `wrong`.
    value: float | str | None = None
    quote: str = ""
    source: str = ""
    source_url: str = ""
    reason: str = ""


class AuditFiling(BaseModel):
    form: str
    filed: str
    period_end: str
    url: str


class AiAuditResponse(BaseModel):
    symbol: str
    verdicts: list[AuditVerdict] = []
    filings: list[AuditFiling] = []
    #: Readers that did not answer: claude, jev, sec_data, filings, 13f.
    failed: list[str] = []
    cost_usd: float = 0.0


class RevenueBreakdownResponse(BaseModel):
    """What a company's revenue is made of, from its periodic reports' XBRL."""

    symbol: str
    quarter: RevenuePeriod | None = None
    year_to_date: RevenuePeriod | None = None
    year: RevenuePeriod | None = None
    #: Newest first.
    years: list[RevenuePeriod] = []
    #: Oldest first.
    quarters: list[RevenuePeriod] = []


class FundamentalsResponse(BaseModel):
    """Trailing-twelve-month fundamentals from filed statements."""

    items: list[FundamentalsItem]


class NewsLink(BaseModel):
    url: str
    domain: str
    at: datetime | None = None


class NewsItem(BaseModel):
    id: str
    kind: str
    symbols: list[str]
    occurred_at: datetime
    title: str
    summary: str
    source: str
    links: list[NewsLink]
    importance: int
    author: str
    #: Macro items only: the released figures and "scheduled" | "released".
    figures: dict | None = None
    status: str | None = None
    #: The model that wrote `summary` on request, and when (UTC, Z); null when no model wrote it.
    model: str | None = None
    written_at: str | None = None
    #: An SEC item with no summary yet, on an internal plan: a summary may be written on request.
    writable: bool = False


class WhySentence(BaseModel):
    text: str
    cites: list[str]


class WhyCandidate(BaseModel):
    id: str
    title: str


class WhyCited(BaseModel):
    id: str
    title: str
    #: The item's first source link; null when it has none.
    url: str | None = None
    domain: str | None = None


class Why(BaseModel):
    session: str
    ret: float
    spx_ret: float
    peer_ret: float | None = None
    large: bool
    explained: bool
    sentences: list[WhySentence]
    #: True once a model wrote the sentences on request (`model` names it).
    written: bool = False
    model: str | None = None
    written_at: str | None = None
    #: The items in the session's window a written why may cite, oldest first.
    candidates: list[WhyCandidate] = []
    #: The items the sentences cite (not "market"), first-cited order, each with its first link.
    cited: list[WhyCited] = []
    author: Literal["equifolio"] = "equifolio"


class EarningsComment(BaseModel):
    period_end: str
    filed: str
    text: str
    model: str | None = None
    written_at: str | None = None
    #: Whether this comment is on the symbol's latest reported quarter.
    latest_quarter: bool = False
    author: Literal["equifolio"] = "equifolio"


class NewsResponse(BaseModel):
    symbol: str
    kind: Literal["company", "fund"]
    why: Why | None = None
    fund_line: str | None = None
    earnings_comment: EarningsComment | None = None
    items: list[NewsItem]
    credits: list[str]
    withheld: list[str]
    #: Page-level tasks a write button may offer ("why", "earnings_comment"); internal plans only.
    writable: list[str] = []


class Mover(BaseModel):
    symbol: str
    ret: float
    why: Why | None = None


class MarketNewsResponse(BaseModel):
    session: str | None
    gainers: list[Mover] | None = None
    losers: list[Mover] | None = None
    macro: list[NewsItem]
    geo: list[NewsItem]
    credits: list[str]
    withheld: list[str]


class MacroResponse(BaseModel):
    items: list[NewsItem]
    credits: list[str]


class NewsWritePrepare(BaseModel):
    task: str
    subject: str


class NewsWriteAccept(BaseModel):
    task: str
    subject: str
    fingerprint: str
    raw: str
    model: str = Field(min_length=1, max_length=200)


class NewsWriteResult(BaseModel):
    """A stored text ("stored"), or the prompt and fingerprint for the app's model ("ready")."""
    status: Literal["stored", "ready"]
    task: str
    subject: str
    prompt: str | None = None
    fingerprint: str | None = None
    text: str | None = None
    sentences: list[WhySentence] | None = None
    model: str | None = None
    written_at: str | None = None
    author: Literal["equifolio"] | None = None
    #: why only
    session: str | None = None
    cited_items: list[str] | None = None
    #: earnings_comment only
    period_end: str | None = None
    filed: str | None = None


class FairValueRow(BaseModel):
    """One stored fair value (admin API). `payload` is the FairValue JSON, kept opaque."""
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(min_length=1, max_length=16)
    source: Literal["model", "review"]
    review_id: str = ""
    payload: str
    fair_value: float | None = None
    upside_pct: float | None = None
    verdict: str = ""
    confidence: str = ""
    reliable: bool
    model_version: int = Field(ge=0, le=65535)
    vq_score: int | None = None
    vq_fifth: int | None = None
    computed_at: datetime


class FairValuePut(BaseModel):
    rows: list[FairValueRow] = Field(max_length=1000)


class FairValueDelete(BaseModel):
    symbols: list[str] = Field(min_length=1, max_length=500)
    source: Literal["model", "review"] = "model"


class AiReviewRow(BaseModel):
    """One AI review run (admin API). result/usage/step_timings are stored as JSON strings."""
    model_config = ConfigDict(extra="forbid")
    review_id: str = Field(min_length=1, max_length=64)
    symbol: str = Field(min_length=1, max_length=16)
    model: str
    status: Literal["running", "done", "failed"]
    started_at: datetime
    finished_at: datetime | None = None
    price_at_review: float | None = None
    used_restricted_inputs: bool = False
    result: dict = Field(default_factory=dict)
    usage: dict = Field(default_factory=dict)
    cost_usd: float | None = None
    step_timings: dict = Field(default_factory=dict)
    error: str = ""


class ValuationRatingRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(min_length=1, max_length=16)
    as_of: date
    score: float | None = None
    model_version: int = Field(ge=0, le=65535)
    not_rated_reason: str = ""
    factors: list = Field(default_factory=list)


class ValuationRatingPut(BaseModel):
    rows: list[ValuationRatingRow] = Field(max_length=1000)


class AuditFindingRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: str = Field(min_length=1, max_length=64)
    symbol: str = Field(min_length=1, max_length=16)
    period_end: str = ""
    detail: str = ""


class AuditFindingPost(BaseModel):
    rows: list[AuditFindingRow] = Field(max_length=1000)


class OverlapMarket(BaseModel):
    share: float
    #: US dollars at the fiscal year's average rate; null without a rate
    dollars: float | None


class OverlapCompany(BaseModel):
    symbol: str
    cik: int | None
    #: mapped | pending (its labels are being mapped; poll again) | no_segment_data
    #: | unmapped (a mapping failed; retried after a day)
    status: Literal["mapped", "pending", "no_segment_data", "unmapped"]
    #: product | segment: which of the filing's splits the markets come from;
    #: whole: it gives none, and all its revenue is in one market
    split_kind: str | None
    fiscal_period_end: str | None
    markets: dict[str, OverlapMarket]
    #: country group or broad region (Asia Pacific) -> share of revenue
    regions: dict[str, float]
    regions_period_end: str | None


class OverlapMix(BaseModel):
    #: the share both certainly have in common
    low: float
    #: the most it could be; equal to `low` unless `upper_bound`
    value: float
    #: an Unsplit line, a broad region or "Other" may or may not be shared
    upper_bound: bool


class OverlapHolders(BaseModel):
    both: int
    a: int
    b: int
    jaccard: float | None
    a_in_b: float | None
    b_in_a: float | None
    quarter: str


class OverlapCorrelation(BaseModel):
    value: float
    #: paired daily returns over the last year
    days: int


class OverlapNamed(BaseModel):
    #: null: that company has no rows in the latest named_competitors build
    a_names_b: int | None
    b_names_a: int | None


class OverlapEtf(BaseModel):
    fund: str
    #: percent of the fund's net assets
    weight_a: float
    weight_b: float


class OverlapPair(BaseModel):
    a: str
    b: str
    same_company: bool
    markets: OverlapMix | None
    regions: OverlapMix | None
    holders: OverlapHolders | None
    correlation: OverlapCorrelation | None
    #: null when neither way is known
    named: OverlapNamed | None
    etfs: list[OverlapEtf]
    similarity: float | None


class CompareOverlapResponse(BaseModel):
    companies: list[OverlapCompany]
    pairs: list[OverlapPair]
    #: correlation is computed from IEX closes
    attribution: str
    attribution_url: str
