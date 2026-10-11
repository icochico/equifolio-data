"""equifolio-data as an MCP server: company fundamentals from SEC filings.

Read-only. Each tool is one or two calls to the equifolio-data API on the
caller's key, shaped so an agent gets the answer and its provenance rather
than the raw payload. See README.md for running it.
"""

from __future__ import annotations

import time
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import shaping
from .client import EquifolioData

INSTRUCTIONS = """\
Company fundamentals for US-listed companies and funds, computed from their SEC
filings (10-K, 10-Q, 8-K, Form 4, 13D/G, N-PORT) by Equifolio.

- Start from a ticker; use find_company when you only have a name.
- Metric ids (for compare_companies, screen_stocks, metric_history) come from
  list_metrics. Units vary: percent metrics are already in percent.
- Every figure carries the period it describes and when it was filed. Quote
  those dates; data is as of the latest filing, not real time.
- explain_metric shows how a figure was computed and the filings behind it.
- Some feeds carry a `use_restriction`. Respect it and pass it on.
- This is research data, not investment advice."""

mcp = MCPServer(
    name="equifolio-data",
    title="Equifolio Data",
    instructions=INSTRUCTIONS,
    version="0.1.0",
    website_url="https://equifolio.ai",
)

READ = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)

Symbol = Annotated[str, Field(description="Ticker, e.g. NVDA", min_length=1, max_length=12)]

_api: EquifolioData | None = None


def api() -> EquifolioData:
    global _api
    if _api is None:
        _api = EquifolioData.from_env()
    return _api


def use_api(client: EquifolioData) -> None:
    """Point the tools at a given client (tests)."""
    global _api, _universe
    _api, _universe = client, None


def sym(s: str) -> str:
    return s.strip().upper()


# The listing universe changes when companies list or delist, not per query.
_UNIVERSE_TTL = 6 * 60 * 60
_universe: tuple[float, list[dict[str, Any]]] | None = None


async def universe() -> list[dict[str, Any]]:
    global _universe
    if _universe is None or time.monotonic() - _universe[0] > _UNIVERSE_TTL:
        body = await api().get("/symbols", {"limit": 100000})
        _universe = (time.monotonic(), body.get("symbols", []))
    return _universe[1]


@mcp.tool(annotations=READ)
async def find_company(
    query: Annotated[str, Field(description="Ticker or part of a company or fund name")],
    limit: Annotated[int, Field(ge=1, le=25)] = 10,
) -> dict[str, Any]:
    """Find tickers by company or fund name. Exact ticker matches come first."""
    return {"query": query, "matches": shaping.search_symbols(await universe(), query, limit)}


@mcp.tool(annotations=READ)
async def company_profile(symbol: Symbol) -> dict[str, Any]:
    """Who a company is (sector, industry, CEO, description) and its trailing-year
    revenue, profit and cash flow beside the year before, with its latest balance
    sheet and share count. All from its own filings."""
    s = sym(symbol)
    profile = await api().get(f"/profile/{s}")
    items = (await api().get("/fundamentals", {"symbols": s})).get("items") or []
    # The API answers an unknown ticker with an empty profile, which an agent
    # would report as a company with no figures.
    if not profile.get("name") and not (items and items[0].get("flows")):
        raise ToolError(
            f"No company found with ticker {s}. Use find_company to look it up by name."
        )
    return shaping.company_summary(profile, items[0] if items else None)


@mcp.tool(annotations=READ)
async def financial_statements(
    symbol: Symbol,
    statement: Literal["income", "balance", "cashflow"] = "income",
    period: Literal["quarterly", "annual"] = "quarterly",
    periods: Annotated[int, Field(ge=1, le=12, description="How many periods, newest first")] = 4,
) -> dict[str, Any]:
    """Line items of an income statement, balance sheet or cash-flow statement
    as filed, one record per period, newest first."""
    s = sym(symbol)
    body = await api().get(f"/statements/{s}", {"statement": statement, "period": period})
    return {
        "symbol": s,
        "statement": statement,
        "period": period,
        "periods": shaping.pivot_statement(body.get("rows") or [], periods),
    }


@mcp.tool(annotations=READ)
async def list_metrics(
    category: Annotated[
        str | None, Field(description="e.g. valuation, profitability, growth, balance_sheet")
    ] = None,
) -> dict[str, Any]:
    """The metric ids the other tools accept, with name, category and unit."""
    body = await api().get("/catalog", {"category": category})
    return {
        "count": body.get("count"),
        "metrics": [
            {k: m.get(k) for k in ("id", "name", "category", "unit")}
            for m in body.get("metrics", [])
        ],
    }


@mcp.tool(annotations=READ)
async def compare_companies(
    symbols: Annotated[list[str], Field(min_length=1, max_length=20)],
    metrics: Annotated[
        list[str], Field(min_length=1, max_length=15, description="Metric ids from list_metrics")
    ],
) -> dict[str, Any]:
    """Latest value of each metric for each company, side by side."""
    return await api().get(
        "/compare", {"symbols": ",".join(sym(s) for s in symbols), "metrics": ",".join(metrics)}
    )


@mcp.tool(annotations=READ)
async def metric_history(
    symbol: Symbol,
    metric: Annotated[str, Field(description="Metric id from list_metrics")],
    period: Literal["quarterly", "annual"] = "quarterly",
    points: Annotated[int, Field(ge=1, le=40)] = 12,
) -> dict[str, Any]:
    """One metric over time for one company, oldest to newest."""
    s = sym(symbol)
    body = await api().get(f"/metrics/{s}", {"metric": metric, "period": period})
    return {
        "symbol": s,
        "metric": metric,
        "period": period,
        "points": shaping.tail_series(body.get("points") or [], points),
    }


@mcp.tool(annotations=READ)
async def explain_metric(
    symbol: Symbol,
    metric: Annotated[str, Field(description="Metric id from list_metrics")],
) -> dict[str, Any]:
    """How a company's metric was computed: its definition, formula and the
    filed facts behind it, with links to the filings."""
    return await api().get(f"/explain/{sym(symbol)}", {"metric": metric})


@mcp.tool(annotations=READ)
async def screen_stocks(
    filters: Annotated[
        list[str],
        Field(
            min_length=1,
            max_length=10,
            description="metric:op:value, op one of gt gte lt lte eq; e.g. roe:gte:20",
        ),
    ],
    order_by: Annotated[str | None, Field(description="Metric id to sort by")] = None,
    descending: bool = True,
    min_market_cap: Annotated[float, Field(ge=0, description="In US dollars")] = 0,
    sector: str | None = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 25,
) -> dict[str, Any]:
    """Companies meeting every condition, with the values that qualified them."""
    params: list[tuple[str, Any]] = [("filter", f) for f in filters]
    params += [
        (k, v)
        for k, v in (
            ("order_by", order_by),
            ("desc", str(descending).lower()),
            ("min_cap", min_market_cap),
            ("sector", sector),
            ("limit", limit),
        )
        if v is not None
    ]
    return await api().get("/discover/screen", params)


@mcp.tool(annotations=READ)
async def find_peers(
    symbol: Symbol, limit: Annotated[int, Field(ge=1, le=25)] = 10
) -> dict[str, Any]:
    """Comparable companies: same SEC industry classification, closest in size."""
    return await api().get(f"/peers/{sym(symbol)}", {"limit": limit})


@mcp.tool(annotations=READ)
async def company_guidance(
    symbol: Symbol, history: Annotated[int, Field(ge=0, le=20)] = 6
) -> dict[str, Any]:
    """The outlook a company has filed (8-K Item 2.02), and its recent restatements,
    each with the sentence it was taken from."""
    return shaping.guidance_summary(await api().get(f"/guidance/{sym(symbol)}"), history)


@mcp.tool(annotations=READ)
async def sec_filings(
    symbol: Symbol, limit: Annotated[int, Field(ge=1, le=50)] = 10
) -> dict[str, Any]:
    """A company's recent material events on Form 8-K, newest first, with links."""
    return await api().get(f"/events/{sym(symbol)}", {"limit": limit})


@mcp.tool(annotations=READ)
async def insider_activity(
    symbol: Symbol, months: Annotated[int, Field(ge=1, le=60)] = 12
) -> dict[str, Any]:
    """Officer and director buying and selling (Form 4), totalled by month."""
    return await api().get(f"/insider-activity/{sym(symbol)}", {"months": months})


FEEDS = {
    "insider_buys": "/discover/insider-buys",
    "deals": "/discover/deals",
    "dilution": "/discover/dilution",
    "guidance_changes": "/discover/guidance-changes",
    "earnings_releases": "/discover/recent-releases",
    "activist_stakes": "/discover/activist-stakes",
}


@mcp.tool(annotations=READ)
async def market_feed(
    feed: Literal[
        "insider_buys",
        "deals",
        "dilution",
        "guidance_changes",
        "earnings_releases",
        "activist_stakes",
    ],
    days: Annotated[int, Field(ge=1, le=90)] = 30,
    min_market_cap: Annotated[float | None, Field(ge=0, description="In US dollars")] = None,
    limit: Annotated[int, Field(ge=1, le=50)] = 15,
) -> dict[str, Any]:
    """What companies have filed lately across the market: insider purchases,
    acquisitions, share issuance, changed outlooks, earnings releases, or new
    activist stakes. Newest or largest first."""
    params: dict[str, Any] = {"days": days, "limit": limit}
    if min_market_cap is not None and feed != "guidance_changes":
        params["min_cap"] = min_market_cap
    return shaping.feed_summary(await api().get(FEEDS[feed], params), limit)


@mcp.tool(annotations=READ)
async def api_usage() -> dict[str, Any]:
    """This API key's plan and how many requests it has left today (UTC)."""
    return await api().get("/usage")


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
