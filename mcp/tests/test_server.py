"""The tools end to end through an MCP client, against a mocked equifolio-data API."""

import asyncio
import json

import httpx
from mcp.client import Client

from equifolio_data_mcp import server
from equifolio_data_mcp.client import EquifolioData

KEY = "ak_test"


def handler(request: httpx.Request) -> httpx.Response:
    assert request.headers["X-API-Key"] == KEY, "every call carries the caller's key"
    path = request.url.path
    if path == "/v1/profile/NVDA":
        return httpx.Response(
            200, json={"symbol": "NVDA", "name": "NVIDIA CORP", "sector": "Technology"}
        )
    if path == "/v1/profile/NOPE":
        return httpx.Response(200, json={"symbol": "NOPE", "sector": "Unknown", "description": ""})
    if path == "/v1/fundamentals":
        sym = request.url.params["symbols"]
        flows = {"revenue": {"value": 1.0, "period_end": "2026-07-26"}} if sym == "NVDA" else {}
        return httpx.Response(200, json={"items": [{"symbol": sym, "flows": flows}]})
    if path == "/v1/usage":
        return httpx.Response(429, json={"detail": "quota"})
    if path == "/v1/discover/screen":
        return httpx.Response(
            200, json={"filters": request.url.params.get_list("filter"), "results": []}
        )
    return httpx.Response(404, json={"detail": f"no route {path}"})


def call(name: str, args: dict) -> tuple[bool, str]:
    async def run():
        server.use_api(EquifolioData("http://test", KEY, transport=httpx.MockTransport(handler)))
        async with Client(server.mcp) as c:
            r = await c.call_tool(name, args)
            return r.is_error, "".join(getattr(x, "text", "") for x in r.content)

    return asyncio.run(run())


def test_lists_fourteen_read_only_tools():
    async def run():
        async with Client(server.mcp) as c:
            return (await c.list_tools()).tools

    tools = asyncio.run(run())
    assert len(tools) == 14
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)


def test_profile_combines_profile_and_fundamentals():
    err, text = call("company_profile", {"symbol": "nvda"})
    assert not err
    body = json.loads(text)
    assert body["name"] == "NVIDIA CORP" and body["trailing_year"]["revenue"]["value"] == 1.0


def test_unknown_ticker_is_an_error_not_an_empty_company():
    err, text = call("company_profile", {"symbol": "NOPE"})
    assert err and "find_company" in text


def test_quota_exhaustion_is_explained():
    err, text = call("api_usage", {})
    assert err and "daily request allowance" in text


def test_screen_sends_each_filter():
    err, text = call("screen_stocks", {"filters": ["roe:gte:20", "pe_ratio:lte:15"]})
    assert not err and json.loads(text)["filters"] == ["roe:gte:20", "pe_ratio:lte:15"]
