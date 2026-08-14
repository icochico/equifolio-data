"""Typed response models for the v1 API. Adding these as `response_model=` gives a
precise OpenAPI schema (the contract an SDK / /docs consume) without changing the
handlers' behavior. Rows with dynamic metric-name keys (screen/compare) keep a
typed envelope with flexible row objects."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict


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


class CompareResponse(BaseModel):
    symbols: list[str]
    metrics: list[str]
    data: list[_Row]


class MetricPoint(BaseModel):
    dt: str
    value: float | None = None


class MetricSeriesResponse(BaseModel):
    symbol: str
    metric: str
    points: list[MetricPoint]


class StatementRow(BaseModel):
    period_end: str
    field: str
    value: float | None = None


class StatementsResponse(BaseModel):
    symbol: str
    statement: str
    period: str
    rows: list[StatementRow]


class Holder(BaseModel):
    name: str
    cik: int | None = None
    shares: float | None = None
    value: float | None = None


class HoldersResponse(BaseModel):
    symbol: str
    holders: list[Holder]


class EodBar(BaseModel):
    dt: str
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    volume: float | None = None
    adj_close: float | None = None


class EodResponse(BaseModel):
    symbol: str
    bars: list[EodBar]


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
    unit: str | None = None
    tier: int | None = None
    definition: str | None = None
    formula: str | None = None
    inputs: list[str]
    sources: list[LineageSource]
    as_reported_filed: str | None = None


class UsageResponse(BaseModel):
    plan: str
    daily_requests: int
    used_today: int
    remaining: int
    history_years: int | None = None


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
    sic: str = ""
    industry: str = ""
    sector: str = "Unknown"
    exchange: str = ""
    fiscal_year_end: str = ""
